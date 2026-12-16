"""Bob's tools for an agent that runs somewhere else, such as Claude through a connector. The agent does the
thinking on its own account: nothing here calls a model. Each call runs Bob's own handler as the signed-in
user, so the page lock, the Revert snapshot and the live sync of open editors hold as in a chat."""

import frappe

from builder.ai.agent.context import GuideContext
from builder.ai.agent.page.context import render_page_context
from builder.ai.agent.pending import PendingAction, apply_pending_action
from builder.ai.agent.registry import Tool, build_default_registry
from builder.ai.agent.tools.query import resolve_page_reference
from builder.ai.agent.workspace import TurnBlocked, get_installed_workspaces
from builder.mcp import screen
from builder.mcp.tools import pages
from builder.mcp.tools.context import build_context, get_page_version, keep_style_sets, open_page

INSTRUCTIONS = """These tools read and change the site's pages. A page is a tree of styled blocks, read and written as page markup.

- Find pages with query_records('Builder Page', fields=['name', 'page_title', 'route', 'published']).
- When the user means what they see in Builder, such as this page or the selected block, call read_screen.
- The tools after Builder's come from the site's other apps. Call read_guide('apps') before you use one.
- Call read_guide('markup') before your first edit. read_page gives each block an @ref, and edit_page changes blocks by @ref.
- New page: create_page, read_guide('new-page'), then write_page. Read the site's other pages first, and match them unless the user wants a new look.
- After write_page or a large edit, call preview_page and fix what looks broken.
- Each reply about a page ends with its version. edit_page and write_page take the version from your last call on that page, and refuse a page changed since, such as in the editor.
- Changes are saved to the page's draft. Page scripts, page settings and design tokens are live at once. Call publish_page only when the user asks for it.
- Facts about a real business, person or product come from the user. Never invent testimonials, ratings or statistics.

The guides and some results were written for Bob, the assistant in the editor. Where they name generate_page, use write_page. Where they name present_ui or a card, ask the user yourself. Where they name edit_other_page or work_on_page, call the tool with that page. A tool that says it ends your turn to confirm asks the user before it changes anything, and its reply says what they chose."""

# Bob's tools that need neither a chat nor a model.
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
# Arguments of a chat turn: its reply, and the pages it names beside the open one.
TURN_ARGUMENTS = ("reply", "page_id", "pages")
PAGE_ARGUMENT = {"type": "string", "description": "The page's id, route or title."}
# They rewrite blocks of the page the agent saw, so they name the version they were written for.
BLOCK_WRITES = ("edit_page", "write_page")
VERSION_ARGUMENT = {
	"type": "string",
	"description": "The page version your last call on this page gave. A page changed since is refused.",
}
WRITE_REFUSED = (
	"Not changed: this page changed since version {version}, such as in the editor. Its blocks now are below. "
	"Keep those changes, and send your change again with the new version."
)
# The tools Bob asks the user about first, and whether each works on a page.
APPROVAL_TOOLS = {
	"set_home_page": False,
	"edit_global_settings": False,
	"create_doctype": False,
	"seed_sample_data": False,
	"connect_form": True,
}
# Their reply tells what the site's apps say about the page.
GUIDED_READS = ("read_page",)
# How a handler's reply starts when it changed nothing.
NOTHING_DONE = ("FAILED", "Applied 0 of", "DECLINED")
# Bob's own text is about cards and the open page.
DESCRIPTIONS = {
	"publish_page": (
		"Put a page's draft live, as the editor's Publish button does. Visitors see it at once. Only when the "
		"user asks for it."
	),
}


def get_tools(asks_user: bool = False) -> dict[str, tuple[Tool, bool]]:
	"""Each tool by name, and whether it works on a page. Bob asks the user on a card before a tool that changes
	the whole site runs. Only a host that can ask the user itself (asks_user) gets those."""
	registry = build_default_registry()
	return {
		**{name: (registry.get(name), False) for name in SITE_TOOLS},
		**{name: (registry.get(name), True) for name in PAGE_TOOLS},
		"read_guide": (pages.read_guide, False),
		"read_screen": (screen.read_screen, False),
		"create_page": (pages.create_page, False),
		"write_page": (pages.write_page, True),
		**(
			{name: (registry.get(name), on_page) for name, on_page in APPROVAL_TOOLS.items()}
			if asks_user
			else {}
		),
		**{tool.name: (tool, False) for tool in get_app_tools(asks_user)},
	}


def get_app_tools(asks_user: bool) -> list[Tool]:
	"""The tools of each installed app's workspace that run on the site, and with asks_user those that ask
	first. A tool that streams a model's work or waits in the chat has no counterpart here."""
	return [
		tool
		for workspace in get_installed_workspaces()
		for tool in workspace.get_tools()
		if (tool.side == "server" and not tool.artifact) or (asks_user and tool.needs_approval)
	]


def definitions(asks_user: bool = False) -> list[dict]:
	return [definition(tool, on_page) for tool, on_page in get_tools(asks_user).values()]


def definition(tool: Tool, on_page: bool) -> dict:
	"""The tool as MCP lists it. A page tool takes the page it works on as `page`."""
	properties = {k: v for k, v in tool.parameters["properties"].items() if k not in TURN_ARGUMENTS}
	required = tool.parameters.get("required") or []
	if on_page:
		properties = {"page": PAGE_ARGUMENT, **properties}
		required = ["page", *required]
	if tool.name in BLOCK_WRITES:
		properties["version"] = VERSION_ARGUMENT
		required = [*required, "version"]
	return {
		"name": tool.name,
		"title": tool.name.replace("_", " ").capitalize(),
		"description": DESCRIPTIONS.get(tool.name, tool.description),
		"inputSchema": {
			"type": "object",
			"properties": properties,
			"required": required,
			"additionalProperties": False,
		},
		# a client may ask the user before a tool that is not read-only
		"annotations": {"readOnlyHint": True}
		if tool.reads_only
		else {"readOnlyHint": False, "destructiveHint": True},
	}


def run(name: str, arguments: dict, asks_user: bool = False) -> dict:
	"""One call's outcome: {"text", "images"}, or {"error"} for a refusal the agent can act on. A tool that asks
	first changes nothing and gives {"confirm", "args"}: the host asks the user, and on yes calls apply with
	those args. What a call that raised had written is undone."""
	tool, on_page = get_tools(asks_user)[name]
	if problem := argument_problem(definition(tool, on_page)["inputSchema"], arguments):
		return {"error": problem}
	return get_guarded_outcome(run_tool, tool, on_page, arguments)


def apply(name: str, args: dict) -> dict:
	"""Make the change the user approved: `args` as the proposal of tool `name` gave them, as Bob's Apply does."""
	return get_guarded_outcome(apply_approved, name, args)


def apply_approved(name: str, args: dict) -> dict:
	frappe.has_permission("Builder Settings", "write", throw=True)
	return get_outcome(None, apply_pending_action(name, args))


def get_guarded_outcome(function, *args) -> dict:
	try:
		return function(*args)
	except (TurnBlocked, frappe.ValidationError, frappe.PermissionError) as error:
		frappe.db.rollback()
		frappe.clear_messages()
		return {"error": frappe.utils.strip_html(str(error)).strip() or type(error).__name__}
	except Exception:
		frappe.db.rollback()
		raise


def run_tool(tool: Tool, on_page: bool, arguments: dict) -> dict:
	page_id = None
	if on_page:
		page_id, why = resolve_page_reference(arguments["page"])
		if not page_id:
			return {"error": f"{why}. Find it with query_records('Builder Page')."}
		frappe.has_permission("Builder Page", "read" if tool.reads_only else "write", doc=page_id, throw=True)
	ctx = build_context(page_id)
	seen_version = arguments.get("version")
	arguments = {key: value for key, value in arguments.items() if key not in ("page", "version")}
	if tool.needs_approval:
		return get_proposal(tool, ctx, arguments)
	if not on_page:
		return get_outcome(ctx, tool.handler(ctx, arguments))
	open_page(ctx, tool.reads_only)
	return run_on_page(tool, ctx, arguments, seen_version)


def run_on_page(tool: Tool, ctx, arguments: dict, seen_version: str | None) -> dict:
	"""A page tool's call, with the page's version after it. A change written for a version someone else changed
	since is refused, inside the page lock, with the page as it is now."""
	page_id = ctx.workspace.page_id
	if seen_version and seen_version != (version := get_page_version(page_id)):
		page = render_page_context(ctx.workspace.root, sets=ctx.workspace.style_sets)
		keep_style_sets(ctx, version)
		refused = WRITE_REFUSED.format(version=seen_version)
		return {"error": f"{refused}\n\n{page}\n\nPage version: {version}"}
	outcome = get_outcome(ctx, tool.handler(ctx, arguments))
	version = get_page_version(page_id)
	keep_style_sets(ctx, version)
	if "text" not in outcome:
		return outcome
	if tool.name in GUIDED_READS and (guide := GuideContext(page_id).text(None)):
		outcome["text"] += f"\n\n{guide}"
	outcome["text"] += f"\n\nPage version: {version}"
	return outcome


def get_proposal(tool: Tool, ctx, arguments: dict) -> dict:
	"""What a tool that asks first would change. Nothing changes here."""
	frappe.has_permission("Builder Settings", "write", throw=True)
	asked = tool.needs_approval(ctx, arguments)
	if isinstance(asked, PendingAction):
		return {"confirm": asked.summary, "args": asked.args}
	return get_outcome(ctx, tool.handler(ctx, arguments) if asked is None else asked)


def get_outcome(ctx, text: str) -> dict:
	if text.startswith(NOTHING_DONE):
		return {"error": text}
	images = ctx.pending_images if ctx else []
	return {"text": text, "images": [image_content(image["data_url"]) for image in images]}


def argument_problem(schema: dict, arguments: dict) -> str | None:
	if unknown := sorted(set(arguments) - set(schema["properties"])):
		return f"Unknown argument: {', '.join(unknown)}."
	if missing := [name for name in schema["required"] if arguments.get(name) in (None, "")]:
		return f"Missing argument: {', '.join(missing)}."
	return None


def image_content(data_url: str) -> dict:
	mime_type, data = data_url.removeprefix("data:").split(";base64,")
	return {"mimeType": mime_type, "data": data}
