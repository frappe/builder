"""Pages beyond the one a turn starts on, and the workspaces a turn opens.

Bob only proposes a new page: it is created when the user confirms the card at the end of
the turn (agent/page_changes.py), and built the turn after. Bob opens an existing page, or an
app's workspace, with open_workspace.
"""

from typing import TYPE_CHECKING

from builder.ai.agent.registry import Tool

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext


def run_create_page(ctx: "ToolContext", args: dict) -> str:
	result = ctx.workspace.page_changes.propose_page(args.get("title"), args.get("route"), args.get("brief"))
	if not result.startswith("FAILED"):
		ctx.workspace.hold_back_cards(ctx)
	return result


def describe_create_page(ctx, args: dict) -> tuple[str, str] | None:
	if title := args.get("title"):
		return f"Proposing a new page: {title}", f"Proposed a new page: {title}"
	return None


create_page = Tool(
	name="create_page",
	describe=describe_create_page,
	label=("Proposing a new page", "Proposed a new page"),
	side="server",
	handler=run_create_page,
	description=(
		"Propose a NEW page for this site, only when the user asks for another page (an empty open "
		"page is built in place with generate_page). Nothing is created now: the user confirms on a "
		"card when your turn ends, and you build it in the turn after, from `brief`, without "
		"touching their canvas. Read the site's routes first and fit this one into them."
	),
	parameters={
		"type": "object",
		"properties": {
			"title": {"type": "string", "description": "The page title, e.g. 'Careers'."},
			"route": {"type": "string", "description": "A free URL path, e.g. 'careers' or 'menu/drinks'."},
			"brief": {
				"type": "string",
				"description": (
					"What the page holds, as you'd brief generate_page: purpose, sections, the site "
					"page whose look it should match. Shown to the user on the card."
				),
			},
		},
		"required": ["title", "route", "brief"],
	},
)


def run_open_workspace(ctx: "ToolContext", args: dict) -> str:
	return ctx.open_workspace(str(args.get("workspace") or "").strip(), args.get("target"))


def describe_open_workspace(ctx, args: dict) -> tuple[str, str] | None:
	if args.get("workspace") == "builder/page" and (target := args.get("target")):
		return f"Opening the page {target}", f"Opened the page {target}"
	if workspace := args.get("workspace"):
		return f"Opening {workspace}", f"Opened {workspace}"
	return None


open_workspace = Tool(
	name="open_workspace",
	side="server",
	handler=run_open_workspace,
	describe=describe_open_workspace,
	label=("Opening a workspace", "Opened a workspace"),
	description=(
		"Open a workspace for the rest of this turn. A tool that works in a workspace runs only "
		"while it is open. 'builder/page' opens an existing page of this site to work on, as if it were "
		"open in the editor, and its outline comes back: edit_page, generate_page for an empty page "
		"and the page scripts then work on it. Edits apply at once, and the user can revert the turn. "
		"Open several pages to change several: each page tool then takes `page` to name one. It works "
		"out of sight: to show the user a page, call show_screen. The "
		"installed apps' sections of your instructions name their workspaces and what to open in them."
	),
	parameters={
		"type": "object",
		"properties": {
			"workspace": {
				"type": "string",
				"description": "'builder/page', or '<app>/<workspace>' as an installed app's section names it.",
			},
			"target": {
				"type": "string",
				"description": "What to open in it. For 'builder/page': the page's id, route, title, or a URL of it on this site.",
			},
		},
		"required": ["workspace"],
	},
)

TOOLS = [create_page, open_workspace]
