"""One call, from the agent's arguments to the reply, in the order it runs. Each call runs Bob's own handler
as the signed-in user, so the page lock, the Revert snapshot and the live sync of open editors hold as in a
chat. What a refused or crashed call had written is undone. A handler that wrote and then reports that it
changed nothing keeps its writes, as in a chat, and its reply says what it did."""

import functools

import frappe
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from builder.ai.agent.context import GuideContext
from builder.ai.agent.page.context import render_page_context
from builder.ai.agent.pending import PendingAction, apply_pending_action
from builder.ai.agent.registry import Tool, is_nothing_done
from builder.ai.agent.tools.query import resolve_page_reference
from builder.ai.agent.workspace import TurnBlocked
from builder.mcp.tools.catalog import BLOCK_WRITES, OfferedTool
from builder.mcp.tools.context import (
	AgentToolContext,
	build_context,
	get_page_version,
	keep_style_sets,
	open_page,
)

WRITE_REFUSED = (
	"Not changed: this page changed since version {version}, such as in the editor. Its blocks now are below. "
	"Keep those changes, and send your change again with the new version."
)
# A block write fails on its markup, or on a style set its agent read more than two hours ago.
BLOCK_WRITE_HELP = (
	"The markup syntax is in read_guide('markup'). A style set such as $s1 lasts two hours after the read_page "
	"that showed it: read the page again, or define the set in your script with `$name {css}`."
)
# Their reply tells what the site's apps say about the page.
GUIDED_READS = ("read_page",)
REFUSALS = (TurnBlocked, frappe.ValidationError, frappe.PermissionError)


def refusals_as_errors(function):
	"""A refusal the agent can act on comes back as {"error"}. Any other exception is raised."""

	@functools.wraps(function)
	def wrapper(*args):
		try:
			return function(*args)
		except REFUSALS as error:
			frappe.db.rollback()
			frappe.clear_messages()
			return {"error": frappe.utils.strip_html(str(error)).strip() or type(error).__name__}
		except Exception:
			frappe.db.rollback()
			raise

	return wrapper


@refusals_as_errors
def run(offered: OfferedTool, arguments: dict) -> dict:
	if problem := argument_problem(offered.input_schema, arguments):
		return {"error": problem}
	if not offered.tool.on_page:
		return run_off_page(offered.tool, arguments)
	page_id, why = resolve_page_reference(arguments["page"])
	if not page_id:
		return {"error": f"{why}. Find it with query_records('Builder Page')."}
	return run_on_page(offered.tool, page_id, arguments)


@refusals_as_errors
def apply(name: str, args: dict) -> dict:
	frappe.has_permission("Builder Settings", "write", throw=True)
	return get_outcome(None, apply_pending_action(name, args))


def run_off_page(tool: Tool, arguments: dict) -> dict:
	ctx = build_context(None)
	if tool.needs_approval:
		return get_proposal(tool, ctx, arguments)
	return get_outcome(ctx, tool.handler(ctx, arguments))


def run_on_page(tool: Tool, page_id: str, arguments: dict) -> dict:
	"""A change written for a page version that someone changed since is refused, inside the page lock."""
	frappe.has_permission("Builder Page", "read" if tool.reads_only else "write", doc=page_id, throw=True)
	ctx = build_context(page_id)
	arguments = dict(arguments)
	del arguments["page"]
	seen_version = arguments.pop("version") if tool.name in BLOCK_WRITES else None
	if tool.needs_approval:
		return get_proposal(tool, ctx, arguments)
	open_page(ctx, tool.reads_only)
	if seen_version and seen_version != (version := get_page_version(page_id)):
		return refuse_stale_write(ctx, seen_version, version)
	return get_page_outcome(tool, ctx, arguments)


def refuse_stale_write(ctx: AgentToolContext, seen_version: str, version: str) -> dict:
	"""The page as it is now, so the agent can send its change again on top of the other changes."""
	page = render_page_context(ctx.workspace.root, sets=ctx.workspace.style_sets)
	keep_style_sets(ctx, version)
	refused = WRITE_REFUSED.format(version=seen_version)
	return {"error": f"{refused}\n\n{page}\n\nPage version: {version}"}


def get_page_outcome(tool: Tool, ctx: AgentToolContext, arguments: dict) -> dict:
	"""The handler's outcome, ending with the page's version for the agent's next call."""
	page_id = ctx.workspace.page_id
	outcome = get_outcome(ctx, tool.handler(ctx, arguments))
	version = get_page_version(page_id)
	keep_style_sets(ctx, version)
	if "text" not in outcome:
		if tool.name in BLOCK_WRITES:
			outcome["error"] += f"\n\n{BLOCK_WRITE_HELP}"
		return outcome
	if tool.name in GUIDED_READS and (guide := GuideContext(page_id).text(None)):
		outcome["text"] += f"\n\n{guide}"
	outcome["text"] += f"\n\nPage version: {version}"
	outcome["structured"] = {"page_version": version}
	return outcome


def get_proposal(tool: Tool, ctx: AgentToolContext, arguments: dict) -> dict:
	"""What a tool that asks first would change. Nothing changes here."""
	frappe.has_permission("Builder Settings", "write", throw=True)
	asked = tool.needs_approval(ctx, arguments)
	if isinstance(asked, PendingAction):
		return {"confirm": asked.summary, "args": asked.args}
	return get_outcome(ctx, tool.handler(ctx, arguments) if asked is None else asked)


def get_outcome(ctx: AgentToolContext | None, text: str) -> dict:
	if is_nothing_done(text):
		return {"error": text}
	images = ctx.pending_images if ctx else []
	return {"text": text, "images": [image_content(image["data_url"]) for image in images]}


def argument_problem(schema: dict, arguments: dict) -> str | None:
	"""The first way the arguments break the tool's input schema, told so the agent can send them again."""
	if missing := [name for name in schema["required"] if arguments.get(name) in (None, "")]:
		return f"Missing argument: {', '.join(missing)}."
	if error := best_match(Draft202012Validator(schema).iter_errors(arguments)):
		where = ".".join(str(part) for part in error.absolute_path)
		return f"Wrong argument {where}: {error.message}." if where else f"Wrong arguments: {error.message}."
	return None


def image_content(data_url: str) -> dict:
	mime_type, data = data_url.removeprefix("data:").split(";base64,")
	return {"mimeType": mime_type, "data": data}
