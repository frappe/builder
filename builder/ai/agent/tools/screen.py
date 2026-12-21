"""show_screen: Bob opens a Builder screen or a Desk form on the user's screen."""

from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit

from builder.ai.agent.registry import Tool
from builder.ai.agent.tools.query import resolve_page_reference
from builder.utils import get_builder_path

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext

DESK_ROOTS = ("desk", "app")


def is_screen_path(path: str) -> bool:
	"""A Builder or Desk screen of this site, and nothing else: opening a path is a GET with the
	user's session, and a GET to /api runs a whitelisted method with no CSRF check. Browsers read
	`//host` and `/\\host` as another site, and resolve `..`, encoded or not."""
	decoded = unquote(path)
	parts = urlsplit(decoded)
	if not decoded.startswith("/") or parts.scheme or parts.netloc or "\\" in decoded:
		return False
	segments = parts.path.split("/")
	return segments[1] in (get_builder_path(), *DESK_ROOTS) and not {".", ".."} & set(segments)


def get_screen_path(page: str | None, path: str) -> tuple[str | None, str]:
	"""The path to open, or None and why."""
	if page:
		page_id, why = resolve_page_reference(page)
		return (f"/{get_builder_path()}/page/{quote(page_id, safe='')}", "") if page_id else (None, why)
	if is_screen_path(path):
		return path, ""
	return None, f"'{path}' is not a Builder screen or a Desk form of this site. Give a URL a tool returned"


def run_show_screen(ctx: "ToolContext", args: dict) -> str:
	path, why = get_screen_path(args.get("page"), (args.get("path") or "").strip())
	if not path:
		return f"FAILED: {why}."
	# the screen may show what this turn just saved
	ctx.events.emit("show_screen", path=path, after_commit=True)
	return f"Opened {path} on the user's screen."


show_screen = Tool(
	name="show_screen",
	side="server",
	handler=run_show_screen,
	label=("Opening it on your screen", "Opened it on your screen"),
	description=(
		"Open something on the user's screen when they ask to open, see or view it. `page` opens a "
		"Builder page in the editor. `path` opens a URL a tool returned, never one you built: a Builder "
		"screen, such as a dashboard view, opens in place with the chat still open, and a Desk form "
		"replaces Builder. Other pages, such as a live page, cannot open: link them in your reply."
	),
	parameters={
		"type": "object",
		"properties": {
			"page": {
				"type": "string",
				"description": "A Builder page to open in the editor: its id, route, title, or a URL of it on this site.",
			},
			"path": {
				"type": "string",
				"description": "Or the path of a Builder screen or a Desk form, starting with /.",
			},
		},
	},
)

TOOLS = [show_screen]
