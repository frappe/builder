"""Which tools an outside agent gets, and how MCP lists each one: Bob's tools that need neither a chat nor a
model, the tools in pages.py and screen.py, and the tools of the site's other apps."""

from dataclasses import dataclass

from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import Tool, build_default_registry
from builder.ai.agent.workspace import get_installed_workspaces
from builder.mcp.tools import pages, screen

# Bob's tools that work in one call. The ones that ask the user first come only with asks_user.
BOB_TOOLS = (
	"query_records",
	"set_design_token",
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
	"set_home_page",
	"edit_global_settings",
	"create_doctype",
	"seed_sample_data",
	"connect_form",
)
# Builder's tools work on the site alone. An app's tool may reach other systems.
BUILDER_TOOLS = (*BOB_TOOLS, "read_guide", "read_screen", "create_page", "write_page")
# Writes that only add, and writes that change nothing more when repeated. Clients choose by these hints which
# calls to ask the user about.
ADDS_ONLY = ("create_page", "set_page_script", "attach_page_script", "create_doctype", "seed_sample_data")
REPEATABLE = (
	"attach_page_script",
	"update_script",
	"detach_page_script",
	"set_page_settings",
	"publish_page",
)
# Arguments of Bob's tools that belong to his chat turn: its reply, and the pages it names among or beside its
# open ones. A tool that works on a page takes PAGE_ARGUMENT in their place.
TURN_ARGUMENTS = ("reply", "page", "page_id", "pages")
PAGE_ARGUMENT = {"type": "string", "description": "The page's id, route or title."}
# They rewrite blocks of the page the agent saw, so they name the version they were written for.
BLOCK_WRITES = ("edit_page", "write_page")
VERSION_ARGUMENT = {
	"type": "string",
	"description": "The page version your last call on this page gave. A page changed since is refused.",
}
# What a page tool gives back besides its text, for a client that reads results as data.
PAGE_OUTPUT = {
	"type": "object",
	"properties": {
		"page_version": {
			"type": "string",
			"description": "Send it as `version` with your next change to the page.",
		}
	},
	"required": ["page_version"],
}


@dataclass(frozen=True)
class OfferedTool:
	"""A tool as an agent gets it. A tool that works on a page takes the page as `page`."""

	tool: Tool

	@property
	def definition(self) -> dict:
		tool = self.tool
		return {
			"name": tool.name,
			"title": tool.name.replace("_", " ").capitalize(),
			"description": tool.mcp_description or tool.description,
			"inputSchema": self.input_schema,
			**({"outputSchema": PAGE_OUTPUT} if self.has_page_version else {}),
			"annotations": self.annotations,
		}

	@property
	def has_page_version(self) -> bool:
		"""A tool that asks first replies after the user's answer, about no page."""
		return self.tool.on_page and not self.tool.needs_approval

	@property
	def annotations(self) -> dict:
		name = self.tool.name
		hints = {"openWorldHint": False} if name in BUILDER_TOOLS else {}
		if self.tool.reads_only:
			return {"readOnlyHint": True, **hints}
		return {
			"readOnlyHint": False,
			"destructiveHint": name not in ADDS_ONLY,
			"idempotentHint": name in REPEATABLE,
			**hints,
		}

	@property
	def input_schema(self) -> dict:
		parameters = self.tool.parameters
		# an app's tool means its own arguments by these names
		dropped = TURN_ARGUMENTS if self.tool.name in BOB_TOOLS else ()
		properties = {k: v for k, v in parameters["properties"].items() if k not in dropped}
		required = [name for name in parameters.get("required") or [] if name not in dropped]
		if self.tool.on_page:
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
	tools = [
		*(registry.get(name) for name in BOB_TOOLS),
		pages.read_guide,
		screen.read_screen,
		pages.create_page,
		pages.write_page,
		*get_app_tools(),
	]
	return {tool.name: OfferedTool(tool) for tool in tools if asks_user or not tool.needs_approval}


def get_app_tools() -> list[Tool]:
	"""The tools of each installed app's workspace that run on the site or ask first. A tool that streams a
	model's work, waits in the chat or needs its app's workspace open has no counterpart here: a call opens
	only the page it names."""
	return [
		tool
		for workspace in get_installed_workspaces()
		for tool in workspace.get_tools()
		if ((tool.side == "server" and not tool.artifact) or tool.needs_approval)
		and tool.require_workspace in (None, PageWorkspace)
	]
