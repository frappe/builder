"""Block editing with a markup edit script (agent/edits.py). edit_page changes an open page: the
workspace applies it to the page's WorkingTree and mirrors the accepted ops to its editor."""

from builder.ai.agent.page.workspace import PAGE_ARG, PageWorkspace
from builder.ai.agent.registry import Tool

EDIT_OPS_DOC = (
	"One op per line, applied in order:\n"
	"@ref <segments>: patch the block. Styles and attrs merge; text, classes and tag replace; "
	"`prop:` with no value removes a style, [-attr] an attribute; `// Name` renames. Several "
	"@refs on one line take the same patch.\n"
	"add @parent [n] | add after @ref | add before @ref: the new blocks indented below "
	"(a whole section with its children is one op).\n"
	"replace @ref: its new version indented below.\n"
	"move @ref to @parent [n] | move @ref after @ref | move @ref before @ref\n"
	"remove @ref [@ref ...]\n"
	"$name {css}: a style set for the lines after it (sets read_page showed work too)."
)


def run_edit_page(ctx, args: dict) -> str:
	content = ctx.workspace.edit(ctx, args.get("ops") or "")
	# a page built this turn gets a preview before the turn may end: its self-review
	# catches empty rows and fonts that never loaded
	if not ctx.workspace.unreviewed_build:
		ctx.propose_reply(str(args.get("reply") or ""))
	return content


edit_page = Tool(
	name="edit_page",
	on_page=True,
	require_workspace=PageWorkspace,
	side="server",
	handler=run_edit_page,
	label=("Editing the page", "Edited the page"),
	description=(
		"Change an open page's blocks with a markup script. Put every edit of the round in "
		"ONE script: each round costs a model call, so a section, a restyle of twenty "
		"blocks or a page-wide translation is one call. Never add script or style "
		"elements, or code in a block's text: JS and CSS go through set_page_script.\n" + EDIT_OPS_DOC
	),
	mcp_description=(
		"Change a page's blocks with an edit script. Put every change you plan for the page in one "
		"script: a section, a restyle of twenty blocks or a page-wide translation is one call. Never add "
		"script or style elements, or code in a block's text: JS and CSS go through set_page_script.\n"
		+ EDIT_OPS_DOC
	),
	parameters={
		"type": "object",
		"properties": {
			"page": PAGE_ARG,
			"ops": {"type": "string", "description": "The edit script."},
			"reply": {
				"type": "string",
				"description": (
					"Your final reply, only when this script is the last thing the request needs: the "
					"turn ends here if every op applies (a failure comes back to you instead). Leave it "
					"out while anything is left (another tool, a preview, a next step); it is never a "
					"progress note like 'next I'll wire the form'."
				),
			},
		},
		"required": ["ops"],
	},
)

TOOLS = [edit_page]
