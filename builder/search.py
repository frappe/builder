"""Search and replace across pages, for the editor's Search panel.

The panel searches the open page on its own canvas. Other pages and components come
from get_search_documents; a replace on other pages arrives as field ops (one whole
value at a path on one block, with the value the panel saw there) and lands only
where the page still holds that value. Each changed page is snapshotted first, saved
as a draft, committed on its own and mirrored to every editor that has it open. Undo
sends the applied ops back turned around, so whatever changed since the replace stays.
"""

import json
import re

import frappe
from frappe import _
from frappe.utils import cint

from builder.ai import locks
from builder.builder.component_versions import walk_blocks
from builder.builder.doctype.builder_snapshot.builder_snapshot import create_snapshot, prune_snapshots
from builder.utils import compact_json, has_page_read, has_page_write

SNAPSHOT_TYPE = "Search Replace"
SNAPSHOT_LABEL = "Before search and replace"
UNDO_SNAPSHOT_LABEL = "Before undoing search and replace"
KEEP_SNAPSHOTS = 10
LOCK_TTL = 60
SAVEPOINT = "search_replace_page"

DEFAULT_LIMIT = 300
MAX_LIMIT = 500
MAX_CONTAINS = 100
MAX_PAGES = 500
MAX_OPS = 20000
MAX_KEY = 200

TAG_NAME = re.compile(r"^[a-z][a-z0-9-]*$", re.IGNORECASE)
PROTECTION_FIELDS = ["is_standard", "is_template", "template_group"]
PAGE_FIELDS = ["name", "page_title", "route", "published", "modified", "draft_blocks", "blocks"]

# The block fields a search reaches, and what an op's path may name below each: a str
# is a map key, an int a list index. Nothing else on a block (children, props, scripts)
# can be written through a replace.
FIELD_PATHS = {
	"innerHTML": (),
	"blockName": (),
	"element": (),
	"classes": (),
	"baseStyles": (str,),
	"tabletStyles": (str,),
	"mobileStyles": (str,),
	"attributes": (str,),
	"customAttributes": (str,),
	"dataKey": (str,),
	"dynamicValues": (int, str),
}


@frappe.whitelist()
@has_page_read()
def get_search_documents(
	contains: str | None = None, exclude_page: str | None = None, limit: int = DEFAULT_LIMIT
) -> dict:
	"""The block trees of the pages and components the user can read, newest first.
	`contains` narrows them in SQL; `truncated` says `limit` left some out."""
	limit = min(max(cint(limit), 1), MAX_LIMIT)
	pattern = like_pattern(contains)
	pages = page_rows(pattern, exclude_page, limit + 1)
	components = component_rows(pattern, limit + 1)
	return {
		"pages": [doc for row in pages[:limit] if (doc := page_document(row))],
		"components": [doc for row in components[:limit] if (doc := component_document(row))],
		"truncated": len(pages) > limit or len(components) > limit,
	}


@frappe.whitelist(methods=["POST"])
@has_page_write()
def replace_in_pages(changes: dict | str) -> dict:
	"""Apply `{page: [op…]}` to each page's working tree.
	Per page: {status, applied, conflicts, applied_ops}, applied_ops being the indexes of the ops that landed."""
	changes = parse_changes(changes)
	return {page: PageReplace(page, ops).run_isolated() for page, ops in sorted(changes.items())}


@frappe.whitelist(methods=["POST"])
@has_page_write()
def undo_replace(changes: dict | str) -> dict:
	"""Undo replace_in_pages with the ops that landed turned around (old and new swapped).
	A value goes back only where the page still holds what the replace wrote, so edits
	made since are kept and come back as conflicts. Per page: as replace_in_pages."""
	changes = parse_changes(changes, skip_invalid=True)
	return {page: PageReplace(page, ops, undo=True).run_isolated() for page, ops in sorted(changes.items())}


class PageReplace:
	"""One page's share of a replace, or of its undo."""

	def __init__(self, page: str, ops: list["FieldOp"], undo: bool = False):
		self.page = page
		self.ops = ops
		self.undo = undo
		# indexes into ops
		self.applied: list[int] = []

	def run_isolated(self) -> dict:
		"""A crash rolls back only this page and reads as its failure; the pages before it
		have committed already."""
		frappe.db.savepoint(SAVEPOINT)
		try:
			return self.run()
		except Exception as error:
			roll_back(error)
			frappe.log_error(
				f"Search and replace failed on {self.page}",
				reference_doctype="Builder Page",
				reference_name=self.page,
			)
			self.applied = []
			return self.result("failed")

	def run(self) -> dict:
		if status := blocked(self.page):
			return self.result(status)
		# the page lock an AI turn holds while it edits the page
		with locks.guard(locks.page_key(self.page), LOCK_TTL) as token:
			if not token:
				return self.result("busy")
			self.apply()
			# commit before the lock goes: the next holder, an AI turn, reads the page
			# without a row lock and must see this draft; it also frees the row for autosaves
			frappe.db.commit()  # nosemgrep
		return self.result("changed" if self.applied else "unchanged")

	def apply(self) -> None:
		tree = PageTree(self.page)
		self.applied = [i for i, op in enumerate(self.ops) if op.apply_to(tree.find(op.block_id))]
		if not self.applied:
			return
		tree.snapshot(UNDO_SNAPSHOT_LABEL if self.undo else SNAPSHOT_LABEL)
		# an undo that brings the page back to what is published leaves no draft behind
		modified = tree.save(drop_draft=self.undo and tree.matches_published())
		ops = [self.ops[i].as_dict() for i in self.applied]
		notify_editors(self.page, ops=ops, modified_before=str(tree.modified), modified_after=str(modified))

	def result(self, status: str) -> dict:
		tried = status in ("changed", "unchanged")
		return {
			"status": status,
			"applied": len(self.applied),
			"conflicts": len(self.ops) - len(self.applied) if tried else 0,
			"applied_ops": self.applied,
		}


def roll_back(error: Exception) -> None:
	# a deadlock has already rolled back the whole transaction, which holds only this page
	if frappe.db.is_deadlocked(error):
		frappe.db.rollback()
	else:
		frappe.db.rollback(save_point=SAVEPOINT)


class PageTree:
	"""A page's working blocks (its draft, else its published blocks), by blockId."""

	def __init__(self, page: str):
		self.page = page
		# the row lock holds an autosave of this page until the replace commits
		row = frappe.db.get_value(
			"Builder Page", page, ["draft_blocks", "blocks", "modified"], as_dict=True, for_update=True
		)
		self.field = "draft_blocks" if row.draft_blocks else "blocks"
		self.stored = row.draft_blocks or row.blocks
		self.published = row.blocks
		self.modified = row.modified
		self.blocks = parse_blocks(self.stored)
		self.by_id: dict[str, dict] = {}
		walk_blocks(self.blocks, lambda block: self.by_id.setdefault(block.get("blockId"), block))

	def find(self, block_id: str) -> dict | None:
		return self.by_id.get(block_id)

	def snapshot(self, label: str) -> None:
		"""Keep the tree exactly as stored, component pins included, as a restore point in version history."""
		create_snapshot("Builder Page", self.page, {self.field: self.stored}, label, SNAPSHOT_TYPE)
		prune_snapshots("Builder Page", self.page, keep=KEEP_SNAPSHOTS, snapshot_type=SNAPSHOT_TYPE)

	def matches_published(self) -> bool:
		return self.blocks == parse_blocks(self.published)

	def save(self, drop_draft: bool = False):
		"""Write the tree as the page's draft; the page's new modified."""
		draft = None if drop_draft else compact_json(self.blocks)
		frappe.db.set_value("Builder Page", self.page, "draft_blocks", draft, update_modified=True)
		return frappe.db.get_value("Builder Page", self.page, "modified")


class FieldOp:
	"""One whole value at `path` on a block's own data: `new` lands only while the
	block still holds `old` there. None stands for absent on both sides."""

	def __init__(self, block_id: str, path: list, old, new):
		self.block_id = block_id
		self.path = path
		self.old = old
		self.new = new

	@classmethod
	def parse(cls, raw) -> "FieldOp":
		if not isinstance(raw, dict) or not isinstance(raw.get("blockId"), str):
			frappe.throw(_("Invalid search and replace request"))
		if not valid_path(raw.get("path")):
			frappe.throw(_("A replacement can't change {0}").format(frappe.as_json(raw.get("path"))))
		op = cls(raw["blockId"], raw["path"], raw.get("old"), raw.get("new"))
		if not op.has_valid_value():
			frappe.throw(_("Invalid replacement value for {0}").format(op.path[0]))
		return op

	def has_valid_value(self) -> bool:
		field = self.path[0]
		if field == "classes":
			return self.new is None or (
				isinstance(self.new, list) and all(isinstance(c, str) for c in self.new)
			)
		if field == "element":
			return self.block_id != "root" and isinstance(self.new, str) and bool(TAG_NAME.match(self.new))
		return self.new is None or isinstance(self.new, str | int | float)

	def apply_to(self, block: dict | None) -> bool:
		if block is None or value_at(block, self.path) != self.old:
			return False
		parent = value_at(block, self.path[:-1])
		if not isinstance(parent, dict):
			return False
		if self.new is None:
			parent.pop(self.path[-1], None)
		else:
			parent[self.path[-1]] = self.new
		return True

	def as_dict(self) -> dict:
		return {"blockId": self.block_id, "path": self.path, "old": self.old, "new": self.new}


def blocked(page: str) -> str | None:
	"""Why a page can't take a replace or its undo; None when it can."""
	row = frappe.db.get_value("Builder Page", page, PROTECTION_FIELDS, as_dict=True)
	if not row:
		return "missing"
	if not frappe.has_permission("Builder Page", "write", doc=page):
		return "forbidden"
	return "read_only" if is_protected(row) else None


def is_protected(row) -> bool:
	"""The editor opens standard pages and shipped template pages read-only outside
	developer mode, so a replace leaves them alone too."""
	if frappe.conf.developer_mode:
		return False
	return bool(row.get("is_standard") or (row.get("is_template") and row.get("template_group")))


def notify_editors(page: str, **payload) -> None:
	"""Every editor with the page open joins its doc room, so each mirrors the write and
	its autosave can't put its older copy back. modified_before tells an editor whether
	its tree is the one the ops were applied to."""
	frappe.publish_realtime(
		"builder_page_ops",
		{"page": page, **payload},
		doctype="Builder Page",
		docname=page,
		after_commit=True,
	)


def page_rows(pattern: str | None, exclude_page: str | None, length: int) -> list:
	filters = {"is_template": 0}
	if exclude_page:
		filters["name"] = ["!=", exclude_page]
	return frappe.get_list(
		"Builder Page",
		fields=PAGE_FIELDS + PROTECTION_FIELDS,
		filters=filters,
		or_filters=contains_filters(pattern, "draft_blocks", "blocks"),
		order_by="modified desc",
		limit=length,
	)


def component_rows(pattern: str | None, length: int) -> list:
	if not frappe.has_permission("Builder Component", "read"):
		return []
	return frappe.get_list(
		"Builder Component",
		fields=["name", "component_name", "modified", "block"],
		or_filters=contains_filters(pattern, "block"),
		order_by="modified desc",
		limit=length,
	)


def contains_filters(pattern: str | None, *fields: str) -> list | None:
	return [[field, "like", pattern] for field in fields] if pattern else None


def page_document(row) -> dict | None:
	if not (blocks := parse_blocks(row.draft_blocks or row.blocks)):
		return None
	return {
		"name": row.name,
		"title": row.page_title or row.name,
		"route": row.route,
		"published": row.published,
		"modified": row.modified,
		"read_only": is_protected(row),
		"root": blocks[0],
	}


def component_document(row) -> dict | None:
	if not (blocks := parse_blocks(row.block)):
		return None
	return {
		"name": row.name,
		"title": row.component_name or row.name,
		"modified": row.modified,
		"root": blocks[0],
	}


def parse_changes(changes, skip_invalid: bool = False) -> dict[str, list["FieldOp"]]:
	"""The request's `{page: [op…]}`, refused whole when it is malformed or too big. A
	malformed op refuses it too, unless `skip_invalid` drops just that op."""
	changes = frappe.parse_json(changes)
	if not isinstance(changes, dict) or len(changes) > MAX_PAGES:
		frappe.throw(_("Invalid search and replace request"))
	if not all(isinstance(ops, list) for ops in changes.values()):
		frappe.throw(_("Invalid search and replace request"))
	if sum(len(ops) for ops in changes.values()) > MAX_OPS:
		frappe.throw(_("Too many replacements in one request"))
	parse = parse_or_skip if skip_invalid else FieldOp.parse
	return {page: [op for raw in ops if (op := parse(raw))] for page, ops in changes.items()}


def parse_or_skip(raw) -> FieldOp | None:
	try:
		return FieldOp.parse(raw)
	except frappe.ValidationError:
		frappe.clear_last_message()
		return None


def valid_path(path) -> bool:
	if not isinstance(path, list) or not path or not isinstance(path[0], str):
		return False
	shape = FIELD_PATHS.get(path[0])
	if shape is None or len(path) != len(shape) + 1:
		return False
	return all(valid_key(key, kind) for key, kind in zip(path[1:], shape, strict=True))


def valid_key(key, kind: type) -> bool:
	if kind is int:
		return isinstance(key, int) and not isinstance(key, bool) and key >= 0
	return isinstance(key, str) and 0 < len(key) <= MAX_KEY and not key.startswith("__")


def parse_blocks(stored: str | None) -> list[dict]:
	"""A stored block tree as its list of root blocks; empty when missing or not valid JSON."""
	try:
		data = json.loads(stored or "")
	except (json.JSONDecodeError, TypeError):
		return []
	return [block for block in (data if isinstance(data, list) else [data]) if isinstance(block, dict)]


def value_at(node, path: list):
	"""The value at `path`; None when any step on the way is missing."""
	for key in path:
		if isinstance(key, int):
			node = node[key] if isinstance(node, list) and key < len(node) else None
		else:
			node = node.get(key) if isinstance(node, dict) else None
	return node


def like_pattern(text: str | None) -> str | None:
	# cut, not refused: a page holding the whole text also holds its first MAX_CONTAINS characters
	text = (text or "")[:MAX_CONTAINS]
	if not text:
		return None
	return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
