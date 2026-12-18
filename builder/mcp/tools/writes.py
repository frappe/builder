"""Changing a page's draft: a targeted edit script, or the whole page from markup. Each change takes the page lock
Bob's turns take, keeps a revert snapshot, goes through the hosting app's content checks (save_draft_blocks,
persist_page) and is mirrored to the user's open editor, whose autosave would otherwise write its older copy back. The
editor then stays read-only while the agent works (hold_open_editors)."""

from contextlib import contextmanager

from builder.ai import locks
from builder.ai import markup as page_markup
from builder.ai.agent.edits import EditScript, composition_notes
from builder.ai.agent.page_changes import sync_open_editors
from builder.ai.agent.tree import WorkingTree
from builder.ai.page_writer import load_page_root, persist_page, save_draft_blocks
from builder.ai.snapshots import capture_page_state, save_revert_snapshot
from builder.mcp.tools.base import Result, Tool, ToolError, page_for, page_label
from builder.mcp.tools.pages import PAGE, hold_open_editors, remembered_sets

LOCK_SECONDS = 60
OUTLINE_LIMIT = 20_000
MAX_DROPPED_LINES = 6
SAVED = "Saved to the page's draft; publish_page puts it live."


def edit_page(page: str, ops: str) -> Result:
	with page_write(page) as page_id:
		root = load_page_root(page_id)
		if root is None:
			raise ToolError("This page has no blocks yet: build it with write_page.")
		before = capture_page_state(page_id)
		tree = WorkingTree(root)
		report, accepted = EditScript(tree, remembered_sets(page_id)).run(ops)
		if not accepted:
			raise ToolError(f"Nothing changed.\n{report}")
		save_revert_snapshot(page_id, before)
		save_draft_blocks(page_id, tree.root)
		sync_open_editors(page_id, tree.root)
	return Result(f"{report}\n{SAVED}{composition_notes(tree.root)}")


def write_page(page: str, markup: str) -> Result:
	with page_write(page) as page_id:
		before = capture_page_state(page_id)
		dropped = []
		root, _data_script = persist_page(page_id, markup, errors=dropped)
		if root is None:
			raise ToolError(f"No blocks came out of that markup.{dropped_note(dropped)}")
		save_revert_snapshot(page_id, before)
		sync_open_editors(page_id, root)
	return Result(
		f"Wrote page {page_label(page_id)}. {SAVED}{dropped_note(dropped)}{composition_notes(root)}\n\n"
		f"Its blocks now (styles left out; read_page shows them):\n{outline(root)}"
	)


@contextmanager
def page_write(ref: str):
	"""The page `ref` names, held against Bob's turns and other writers while it changes."""
	page_id = page_for(ref, "write")
	with locks.guard(locks.page_key(page_id), LOCK_SECONDS) as token:
		if not token:
			raise ToolError(
				"Bob, the editor's own assistant, is changing this page right now. Try again in a minute."
			)
		yield page_id
	hold_open_editors(page_id)


def dropped_note(lines: list[str]) -> str:
	if not lines:
		return ""
	listed = "; ".join(lines[:MAX_DROPPED_LINES])
	return f"\nDROPPED LINES: {len(lines)} line(s) didn't parse and are missing from the page ({listed})."


def outline(root: dict) -> str:
	text = page_markup.dump_block(root, refs=page_markup.short_refs(root), styles=False, max_text=60)
	if len(text) <= OUTLINE_LIMIT:
		return text
	kept = text[:OUTLINE_LIMIT].rsplit("\n", 1)[0]
	return f"{kept}\n… ({text.count(chr(10)) - kept.count(chr(10))} more blocks)"


TOOLS = (
	Tool(
		name="edit_page",
		title="Edit a page",
		description=(
			"Change a page's blocks with an edit script, using the @refs from your latest read_page of it. Put "
			"every change of one request in one script. Never add script or style elements or code in a block's "
			"text. Each op is one line, applied in order:\n"
			"@ref <segments>: patch the block. Styles and attrs merge; text, classes and tag replace; `prop:` "
			"with no value removes a style, [-attr] an attribute; `// Name` renames. Several @refs on one line "
			"take the same patch.\n"
			"add @parent [n] | add after @ref | add before @ref: the new blocks indented below (a whole section "
			"with its children is one op).\n"
			"replace @ref: its new version indented below.\n"
			"move @ref to @parent [n] | move @ref after @ref | move @ref before @ref\n"
			"remove @ref [@ref ...]\n"
			"$name {css}: a style set for the lines after it (the sets read_page showed work too).\n"
			"get_guide('markup') explains the block syntax."
		),
		properties={"page": PAGE, "ops": {"type": "string", "description": "The edit script."}},
		required=("page", "ops"),
		handler=edit_page,
	),
	Tool(
		name="write_page",
		title="Write a whole page",
		description=(
			"Replace a page's blocks with a whole page written in page markup: for an empty page or a full "
			"redesign. Read get_guide('build') before your first one, and read_page the site's existing pages "
			"so the new one matches them. For smaller changes use edit_page."
		),
		properties={
			"page": PAGE,
			"markup": {"type": "string", "description": "The whole page as page markup."},
		},
		required=("page", "markup"),
		handler=write_page,
		destructive=True,
	),
)
