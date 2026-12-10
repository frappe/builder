"""New pages. Bob only proposes one: the page is created when the user confirms
the card at the end of the turn (agent/page_changes.py), and built the turn after."""

from typing import TYPE_CHECKING

from builder.ai.agent.page.workspace import on_pages
from builder.ai.agent.registry import Tool

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner


def run_create_page(ctx: "AgentRunner", args: dict) -> str:
	return ctx.workspace.page_changes.propose_page(args.get("title"), args.get("route"), args.get("brief"))


def describe_create_page(ctx, args: dict) -> tuple[str, str] | None:
	if title := args.get("title"):
		return f"Proposing a new page: {title}", f"Proposed a new page: {title}"
	return None


create_page = Tool(
	name="create_page",
	describe=describe_create_page,
	label=("Proposing a new page", "Proposed a new page"),
	side="server",
	available=on_pages,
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

TOOLS = [create_page]
