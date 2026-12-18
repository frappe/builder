"""The tools Bob has no counterpart for. His own create_page waits for a card in the chat, his generate_page
calls a model, and his guides come with his prompt."""

from typing import TYPE_CHECKING

from builder.ai.agent.context import GuideContext
from builder.ai.agent.edits import composition_notes
from builder.ai.agent.page.context import render_page_context
from builder.ai.agent.page_changes import create_page as insert_page
from builder.ai.agent.registry import Tool
from builder.ai.agent.tools.generate import dropped_lines_note
from builder.ai.agent.tools.settings import emit_refetch
from builder.ai.page_writer import persist_page
from builder.ai.prompts import Prompts
from builder.ai.skills import Skills
from builder.mcp.tools.context import get_page_version

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext

GUIDES = {
	"markup": lambda: f"{Prompts.MARKUP}\n\n{Prompts.STYLING_RULES}\n\n{Prompts.AI_TELLS}",
	"new-page": lambda: Skills.read("new-page"),
	"components": lambda: Skills.read("components"),
	# Each app's guide for a chat with no page, as Bob gets it on the dashboard
	"apps": lambda: GuideContext().text(None) or "The site has no other app with tools.",
}


def run_create_page(ctx: "ToolContext", args: dict) -> str:
	page = insert_page(args)
	if page["status"] != "created":
		return f"FAILED: {page['detail']}."
	return (
		f"Created page {page['page_id']}. It is empty and not published: build it with write_page.\n\n"
		f"Page version: {get_page_version(page['page_id'])}"
	)


def run_write_page(ctx: "ToolContext", args: dict) -> str:
	workspace = ctx.workspace
	root, data_script = persist_page(workspace.page_id, args["markup"], errors=workspace.generation_errors)
	if root is None:
		return f"FAILED: that markup holds no blocks.{dropped_lines_note(ctx)}"
	workspace.replace_blocks(ctx, root)
	if data_script:
		emit_refetch(ctx, "page_data")
	return (
		f"Saved to the page's draft.{dropped_lines_note(ctx)}{composition_notes(root)}\n\n"
		f"{render_page_context(root, sets=workspace.style_sets)}"
	)


def run_read_guide(ctx: "ToolContext", args: dict) -> str:
	if guide := GUIDES.get(args["name"]):
		return guide()
	return f"FAILED: no guide '{args['name']}'. Guides: {', '.join(GUIDES)}."


create_page = Tool(
	name="create_page",
	side="server",
	handler=run_create_page,
	description=(
		"Create an empty page that is not published. Query the site's routes first, and fit this one into them."
	),
	parameters={
		"type": "object",
		"properties": {
			"title": {"type": "string", "description": "The page title, e.g. 'Careers'."},
			"route": {"type": "string", "description": "A free URL path, e.g. 'careers' or 'menu/drinks'."},
		},
		"required": ["title", "route"],
	},
)

write_page = Tool(
	name="write_page",
	on_page=True,
	side="server",
	handler=run_write_page,
	description=(
		"Replace all of a page's blocks with a page you wrote in page markup: for an empty page or a full "
		"redesign. Call read_guide('markup') and read_guide('new-page') before your first one. Smaller changes "
		"go through edit_page."
	),
	parameters={
		"type": "object",
		"properties": {"markup": {"type": "string", "description": "The whole page in page markup."}},
		"required": ["markup"],
	},
)

read_guide = Tool(
	name="read_guide",
	side="server",
	reads_only=True,
	handler=run_read_guide,
	description=(
		"Read a guide before the work it covers. 'markup': the block markup and styling rules, for any edit. "
		"'new-page': how to design a whole page. 'components': how to work with shared components. "
		"'apps': the site's other apps and how to use their tools."
	),
	parameters={
		"type": "object",
		"properties": {"name": {"type": "string", "enum": list(GUIDES)}},
		"required": ["name"],
	},
)
