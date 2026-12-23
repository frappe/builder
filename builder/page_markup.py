"""A page's blocks as markup (builder/ai/markup.py), for agents outside the editor: read the draft
with each block's @ref, change it with an edit script, or write a whole new draft. The format and
edit ops are Bob's, and so are the guards: Bob's working tree applies every op, and his page lock
keeps an edit from landing in the middle of one of his turns. reference/markup.md in Builder's
skill documents them."""

from contextlib import contextmanager

import frappe
from frappe import _

from builder.ai import locks, markup, page_writer
from builder.ai.agent.edits import EditScript, composition_notes
from builder.ai.agent.page.context import render_page_context, render_selected_context
from builder.ai.agent.tools.scripts import page_scripts
from builder.ai.agent.tree import WorkingTree
from builder.builder.page_versions import save_page_version

# The style sets a read showed, which the reader's next edit scripts may use by name. Kept apart
# from the tree: an edit renumbers the sets a fresh dump would find.
SETS_KEY = "builder_markup_sets"
SETS_SECONDS = 6 * 60 * 60
LOCK_SECONDS = 60
OUTLINE_LIMIT = 20_000
EMPTY = "The page has no blocks yet: write_page builds it from markup."
BUSY = "Bob is working on this page right now. Try again in a minute."
KEEPS_DATA_SCRIPT = (
	"the markup lists repeated items inline, which would replace this page's data script. Bind repeat() to a key "
	"the data script sets, or write the items as blocks."
)
SETS_DATA_SCRIPT = (
	"The repeated items the markup listed inline are now the page's data script, which is live at once, unlike "
	"the draft's blocks."
)


@frappe.whitelist(methods=["GET"])
def read_page(page: str, ref: str | None = None) -> str:
	"""The page's draft as markup, with its style sets and each block's @ref; past a size limit an
	outline, with `ref` to read one block in full."""
	return PageMarkup(page, "read").read(ref)


@frappe.whitelist(methods=["POST"])
def edit_page(page: str, ops: str) -> str:
	"""Run an edit script on the page's draft. Ops that apply are saved; each failure is named."""
	return PageMarkup(page, "write").edit(ops)


@frappe.whitelist(methods=["POST"])
def write_page(page: str, markup: str) -> str:
	"""Replace the page's draft with a whole tree written in markup. A page that had blocks gets a
	snapshot first, named in the reply, to restore with the page's restore_snapshot."""
	return PageMarkup(page, "write").write(markup)


class PageMarkup:
	def __init__(self, page: str, permission: str):
		self.doc = frappe.get_doc("Builder Page", page)
		self.doc.check_permission(permission)
		self.page = self.doc.name

	def read(self, ref: str | None = None) -> str:
		root = page_writer.load_page_root(self.page)
		if root is None:
			return f"{self.label()}. {EMPTY}"
		if ref:
			text = render_selected_context(root, [ref])
			if not text:
				frappe.throw(
					_("No block @{0} on this page").format(ref.lstrip("@")), frappe.DoesNotExistError
				)
		else:
			sets: dict = {}
			text = render_page_context(root, (), sets)
			self.remember_sets(sets)
		return "\n\n".join(part for part in (f"{self.label()}.", text, self.scripts()) if part)

	def edit(self, ops: str) -> str:
		with self.locked():
			root = page_writer.load_page_root(self.page)
			if root is None:
				return f"FAILED: {EMPTY}"
			tree = WorkingTree(root)
			report, accepted = EditScript(tree, self.sets(root)).run(ops)
			if accepted:
				page_writer.save_draft_blocks(self.page, tree.root)
				commit()
		return report + composition_notes(tree.root)

	def write(self, text: str) -> str:
		errors: list = []
		blocks, data_script = page_writer.expand_page_markup(text, errors=errors)
		if not blocks:
			return "FAILED: no block in the markup parsed, so the draft is unchanged." + dropped(errors)
		if data_script and (self.doc.page_data_script or "").strip():
			return f"FAILED: {KEEPS_DATA_SCRIPT}"
		with self.locked():
			snapshot = self.snapshot()
			root, _data_script = page_writer.persist_page(self.page, text, [])
			commit()
		frappe.cache.delete_value(self.sets_key())
		lines = [f"Wrote the draft of {self.label()}."]
		if snapshot:
			lines.append(
				f"The draft before it is snapshot {snapshot}: its restore_snapshot method puts it back."
			)
		if data_script:
			lines.append(SETS_DATA_SCRIPT)
		return "\n".join(lines) + dropped(errors) + composition_notes(root) + "\n\n" + outline(root)

	def snapshot(self) -> str | None:
		"""A snapshot of the page as it is, unless it has no blocks: a new one, or the last manual one when nothing
		changed since."""
		if page_writer.load_page_root(self.page) is None:
			return None
		return save_page_version(self.page, "Manual", "Before write_page") or frappe.db.get_value(
			"Builder Snapshot",
			{"reference_doctype": "Builder Page", "reference_name": self.page, "snapshot_type": "Manual"},
			"name",
			order_by="creation desc",
		)

	def label(self) -> str:
		return f"Page {self.page} '{self.doc.page_title or ''}' (route /{self.doc.route or ''})"

	def scripts(self) -> str:
		names = [f"{row['script_name']} ({row['script_type']})" for row in page_scripts(self.page)]
		if not names:
			return ""
		return (
			"Client scripts linked to this page (read one with get_document, Builder Client Script): "
			+ ", ".join(names)
		)

	@contextmanager
	def locked(self):
		"""Bob's page lock, held for one call, so an edit never interleaves with his turn."""
		key = locks.page_key(self.page)
		token = locks.acquire(key, LOCK_SECONDS)
		if token is None:
			frappe.throw(_(BUSY), frappe.ValidationError)
		try:
			yield
		finally:
			locks.release(key, token)

	def sets_key(self) -> str:
		return f"{SETS_KEY}:{frappe.session.user}:{self.page}"

	def remember_sets(self, sets: dict) -> None:
		frappe.cache.set_value(self.sets_key(), sets, expires_in_sec=SETS_SECONDS)

	def sets(self, root: dict) -> dict:
		"""The sets the caller's last read showed, else the ones the page shows now."""
		remembered = frappe.cache.get_value(self.sets_key())
		if remembered is not None:
			return remembered
		found: dict = {}
		markup.dump_block(root, refs=markup.short_refs(root), sets=found)
		return found


def commit() -> None:
	"""Before the page lock goes: whatever takes it next, Bob's turn or another edit, reads this draft."""
	frappe.db.commit()  # nosemgrep


def outline(root: dict) -> str:
	"""Every block with its @ref and text, styles left out, for the edits that follow a write."""
	text = markup.dump_block(root, refs=markup.short_refs(root), styles=False)
	if len(text) > OUTLINE_LIMIT:
		text = text[:OUTLINE_LIMIT] + "\n… (read_page shows the rest)"
	return "The draft's blocks, with the @refs edit_page takes:\n" + text


def dropped(errors: list) -> str:
	if not errors:
		return ""
	shown = "\n".join(f"- {error}" for error in errors[:10])
	more = f"\n- and {len(errors) - 10} more" if len(errors) > 10 else ""
	return f"\n{len(errors)} line(s) did not parse and were left out:\n{shown}{more}"
