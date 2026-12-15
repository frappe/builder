"""Bob's tools for an agent that runs somewhere else, such as Claude through a connector. The agent does the
thinking on its own account: nothing here calls a model. Each call runs Bob's own handler as the signed-in
user, so the page lock, the Revert snapshot and the live sync of open editors hold as in a chat."""

import frappe

from builder.ai.agent.registry import Tool, build_default_registry
from builder.ai.agent.tools.query import resolve_page_reference
from builder.ai.agent.workspace import TurnBlocked
from builder.mcp.tools import pages
from builder.mcp.tools.context import build_context, keep_style_sets, open_page

INSTRUCTIONS = """These tools read and change the site's pages. A page is a tree of styled blocks, read and written as page markup.

- Find pages with query_records('Builder Page', fields=['name', 'page_title', 'route', 'published']).
- Call read_guide('markup') before your first edit. read_page gives each block an @ref, and edit_page changes blocks by @ref.
- New page: create_page, read_guide('new-page'), then write_page. Read the site's other pages first, and match them unless the user wants a new look.
- After write_page or a large edit, call preview_page and fix what looks broken.
- Changes are saved to the page's draft. Page scripts, page settings and design tokens are live at once. Call publish_page only when the user asks for it.
- Facts about a real business, person or product come from the user. Never invent testimonials, ratings or statistics.

The guides and some results were written for Bob, the assistant in the editor. Where they name generate_page, use write_page. Where they name present_ui or a card, ask the user yourself. Where they name edit_other_page or work_on_page, call the tool with that page."""

# Bob's tools that need neither a chat nor a model. The ones that ask the user on a card stay out.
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
# How a handler's reply starts when it changed nothing.
NOTHING_DONE = ("FAILED", "Applied 0 of")
# Bob's own text is about cards and the open page.
DESCRIPTIONS = {
	"publish_page": (
		"Put a page's draft live, as the editor's Publish button does. Visitors see it at once. Only when the "
		"user asks for it."
	),
}


def get_tools() -> dict[str, tuple[Tool, bool]]:
	"""Each tool by name, and whether it works on a page."""
	registry = build_default_registry()
	return {
		**{name: (registry.get(name), False) for name in SITE_TOOLS},
		**{name: (registry.get(name), True) for name in PAGE_TOOLS},
		"read_guide": (pages.read_guide, False),
		"create_page": (pages.create_page, False),
		"write_page": (pages.write_page, True),
	}


def definitions() -> list[dict]:
	return [definition(tool, on_page) for tool, on_page in get_tools().values()]


def definition(tool: Tool, on_page: bool) -> dict:
	"""The tool as MCP lists it. A page tool takes the page it works on as `page`."""
	properties = {k: v for k, v in tool.parameters["properties"].items() if k not in TURN_ARGUMENTS}
	required = tool.parameters.get("required") or []
	if on_page:
		properties = {"page": PAGE_ARGUMENT, **properties}
		required = ["page", *required]
	return {
		"name": tool.name,
		"description": DESCRIPTIONS.get(tool.name, tool.description),
		"inputSchema": {
			"type": "object",
			"properties": properties,
			"required": required,
			"additionalProperties": False,
		},
		"annotations": {"readOnlyHint": tool.reads_only},
	}


def run(name: str, arguments: dict) -> dict:
	"""One call's outcome: {"text", "images"}, or {"error"} for a refusal the agent can act on. What a call
	that raised had written is undone."""
	tool, on_page = get_tools()[name]
	if problem := argument_problem(definition(tool, on_page)["inputSchema"], arguments):
		return {"error": problem}
	try:
		return run_tool(tool, on_page, arguments)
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
	if on_page:
		open_page(ctx, tool.reads_only)
	text = tool.handler(ctx, {key: value for key, value in arguments.items() if key != "page"})
	if on_page:
		keep_style_sets(ctx)
	if text.startswith(NOTHING_DONE):
		return {"error": text}
	return {"text": text, "images": [image_content(image["data_url"]) for image in ctx.pending_images]}


def argument_problem(schema: dict, arguments: dict) -> str | None:
	if unknown := sorted(set(arguments) - set(schema["properties"])):
		return f"Unknown argument: {', '.join(unknown)}."
	if missing := [name for name in schema["required"] if arguments.get(name) in (None, "")]:
		return f"Missing argument: {', '.join(missing)}."
	return None


def image_content(data_url: str) -> dict:
	mime_type, data = data_url.removeprefix("data:").split(";base64,")
	return {"mimeType": mime_type, "data": data}
