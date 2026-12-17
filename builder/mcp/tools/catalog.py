"""Which tools an outside agent gets, and how MCP lists each one: Bob's tools that need neither a chat nor a
model, the tools in pages.py and screen.py, and the tools of the site's other apps."""

from dataclasses import dataclass

from builder.ai.agent.registry import Tool, build_default_registry
from builder.ai.agent.workspace import get_installed_workspaces
from builder.mcp.tools import pages, screen

SITE_TOOLS = ("query_records", "set_design_token")
PAGE_TOOLS = (
	"read_page",
	"edit_page",
	"preview_page",
	"get_page_scripts",
	"set_page_script",
	"attach_page_script",
	"update_script",
	"detach_page_script",
	"set_page_settings",
	"publish_page",
)
# The tools Bob asks the user about first, and whether each works on a page.
APPROVAL_TOOLS = {
	"set_home_page": False,
	"edit_global_settings": False,
	"create_doctype": False,
	"seed_sample_data": False,
	"connect_form": True,
}
# Arguments of a chat turn: its reply, and the pages it names beside the open one.
TURN_ARGUMENTS = ("reply", "page_id", "pages")
PAGE_ARGUMENT = {"type": "string", "description": "The page's id, route or title."}
# They rewrite blocks of the page the agent saw, so they name the version they were written for.
BLOCK_WRITES = ("edit_page", "write_page")
VERSION_ARGUMENT = {
	"type": "string",
	"description": "The page version your last call on this page gave. A page changed since is refused.",
}
# Bob's own text is about cards and the open page.
DESCRIPTIONS = {
	"publish_page": (
		"Put a page's draft live, as the editor's Publish button does. Visitors see it at once. Only when the "
		"user asks for it."
	),
}


@dataclass(frozen=True)
class OfferedTool:
	"""A tool as an agent gets it. A tool that works on a page takes the page as `page`."""

	tool: Tool
	works_on_page: bool

	@property
	def definition(self) -> dict:
		tool = self.tool
		return {
			"name": tool.name,
			"title": tool.name.replace("_", " ").capitalize(),
			"description": DESCRIPTIONS.get(tool.name, tool.description),
			"inputSchema": self.input_schema,
			# a client may ask the user before a tool that is not read-only
			"annotations": {"readOnlyHint": True}
			if tool.reads_only
			else {"readOnlyHint": False, "destructiveHint": True},
		}

	@property
	def input_schema(self) -> dict:
		parameters = self.tool.parameters
		properties = {k: v for k, v in parameters["properties"].items() if k not in TURN_ARGUMENTS}
		required = parameters.get("required") or []
		if self.works_on_page:
			properties = {"page": PAGE_ARGUMENT, **properties}
			required = ["page", *required]
		if self.tool.name in BLOCK_WRITES:
			properties["version"] = VERSION_ARGUMENT
			required = [*required, "version"]
		return {
			"type": "object",
			"properties": properties,
			"required": required,
			"additionalProperties": False,
		}


def get_offered_tools(asks_user: bool = False) -> dict[str, OfferedTool]:
	"""Each tool by name, in the order an agent sees them. The tools that ask first come only with asks_user."""
	registry = build_default_registry()
	offered = [
		*(OfferedTool(registry.get(name), False) for name in SITE_TOOLS),
		*(OfferedTool(registry.get(name), True) for name in PAGE_TOOLS),
		OfferedTool(pages.read_guide, False),
		OfferedTool(screen.read_screen, False),
		OfferedTool(pages.create_page, False),
		OfferedTool(pages.write_page, True),
		*(OfferedTool(registry.get(name), on_page) for name, on_page in APPROVAL_TOOLS.items() if asks_user),
		*(OfferedTool(tool, False) for tool in get_app_tools(asks_user)),
	]
	return {offered_tool.tool.name: offered_tool for offered_tool in offered}


def get_app_tools(asks_user: bool) -> list[Tool]:
	"""The tools of each installed app's workspace that run on the site, and with asks_user those that ask
	first. A tool that streams a model's work or waits in the chat has no counterpart here."""
	return [
		tool
		for workspace in get_installed_workspaces()
		for tool in workspace.get_tools()
		if (tool.side == "server" and not tool.artifact) or (asks_user and tool.needs_approval)
	]
