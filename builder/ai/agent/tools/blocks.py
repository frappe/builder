"""Block editing with a markup edit script (agent/edits.py). edit_page changes the working
page: the workspace applies it to the WorkingTree and mirrors the accepted ops to the canvas.
edit_other_page changes another page: the edit waits for the user's OK on a card."""

from builder.ai.agent.page_changes import page_row
from builder.ai.agent.registry import Tool
from builder.ai.agent.tools.query import resolve_page_reference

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
	if ctx.workspace.unreviewed_build:
		return content
	reply = str(args.get("reply") or "")
	# a reply on edits that changed the look waits for one look at them; a failure goes back anyway
	if reply and "FAILED" not in content and (look := ctx.workspace.look(ctx)):
		ctx.hold_reply(reply)
		return f"{content}\n\n{look}"
	ctx.propose_reply(reply)
	return content


def describe_edit_other_page(ctx, args: dict) -> tuple[str, str]:
	"""Names the page, since none of the edit shows on the canvas. The handler swaps in
	what changed once the edit applies."""
	page_id, _ = resolve_page_reference(str(args.get("page") or ""))
	title = page_row(page_id)["title"] if page_id else "another page"
	return f"Preparing changes to {title}", f"No changes landed on {title}"


def hold_other_page_edit(ctx, args: dict) -> str:
	"""Check an edit to another page against it and hold it for the user's OK."""
	page_id, why = resolve_page_reference(str(args.get("page") or ""))
	if not page_id:
		return f"FAILED: {why}. Nothing was changed."
	if page_id == ctx.workspace.page_id:
		return "FAILED: that is your working page. Change it with edit_page. Nothing was changed."
	content, changes = ctx.workspace.page_changes.edit(
		page_id, args.get("ops") or "", ctx.workspace.style_sets
	)
	if "FAILED" in content:
		ctx.tool_failures.append(f"edit_other_page({page_id}): {content}")
	if changes:
		ctx.workspace.hold_back_cards(ctx)
		ctx.events.set_done_summary(f"Prepared for {page_row(page_id)['title']}: {'; '.join(changes)}")
	return content


edit_page = Tool(
	name="edit_page",
	side="server",
	handler=run_edit_page,
	label=("Editing the page", "Edited the page"),
	description=(
		"Change the open page's blocks with a markup script. Put every edit of the round in "
		"ONE script: each round costs a model call, so a section, a restyle of twenty "
		"blocks or a page-wide translation is one call. Never add script or style "
		"elements, or code in a block's text: JS and CSS go through set_page_script.\n" + EDIT_OPS_DOC
	),
	parameters={
		"type": "object",
		"properties": {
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

edit_other_page = Tool(
	name="edit_other_page",
	describe=describe_edit_other_page,
	side="server",
	description=(
		"Change another page of this site with an edit_page script, using refs from a read_page "
		"of it this turn. The edits are held, not applied: the user confirms them on a card when "
		"your turn ends, so your reply says what you prepared, never that it's done."
	),
	parameters={
		"type": "object",
		"properties": {
			"page": {"type": "string", "description": "The page's id, route or title."},
			"ops": {"type": "string", "description": "The edit script."},
		},
		"required": ["page", "ops"],
	},
	handler=hold_other_page_edit,
)

TOOLS = [edit_page, edit_other_page]
