# Copyright (c) 2026, Frappe Technologies Pvt Ltd and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from builder.utils import compact_json


class BuilderSnapshot(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		data: DF.Code
		label: DF.Data | None
		reference_doctype: DF.Link
		reference_name: DF.Data
		snapshot_type: DF.Data | None
	# end: auto-generated types

	def after_delete(self):
		if self.reference_doctype == "Builder Page":
			from builder.builder.page_versions import delete_unpinned_versions

			delete_unpinned_versions(frappe.parse_json(self.data))


def take_snapshot(reference_doctype, reference_name, data: dict, label=None, snapshot_type=None):
	"""Store `data` as a snapshot. Returns None when it matches the latest snapshot of `snapshot_type`."""
	# lock the row so concurrent calls can't both pass the unchanged check before either inserts
	frappe.db.get_value(reference_doctype, reference_name, "name", for_update=True)
	if get_latest_snapshot_data(reference_doctype, reference_name, snapshot_type) == compact_json(data):
		return None
	return create_snapshot(reference_doctype, reference_name, data, label, snapshot_type)


def ensure_snapshot(
	reference_doctype, reference_name, data: dict, snapshot_type, keep=None, pinned_in=()
) -> str:
	"""Return the latest snapshot of `snapshot_type` when it holds `data`, else store a new one.

	After it stores a new one, it prunes the older ones beyond `keep` (see `prune_snapshots`)."""
	latest = frappe.db.get_value(
		"Builder Snapshot",
		{
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"snapshot_type": snapshot_type,
		},
		["name", "data"],
		order_by="creation desc",
		as_dict=True,
	)
	if latest and latest.data == compact_json(data):
		return latest.name
	name = create_snapshot(reference_doctype, reference_name, data, snapshot_type=snapshot_type)
	if keep:
		prune_snapshots(reference_doctype, reference_name, keep, snapshot_type, pinned_in)
	return name


def create_snapshot(reference_doctype, reference_name, data: dict, label=None, snapshot_type=None):
	"""Store an already-captured `{fieldname: value}` dict as a snapshot."""
	snapshot = frappe.get_doc(
		{
			"doctype": "Builder Snapshot",
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"data": compact_json(data),
			"label": label,
			"snapshot_type": snapshot_type,
		}
	).insert(ignore_permissions=True)
	return snapshot.name


def get_latest_snapshot_data(reference_doctype, reference_name, snapshot_type=None) -> str | None:
	filters = {"reference_doctype": reference_doctype, "reference_name": reference_name}
	if snapshot_type:
		filters["snapshot_type"] = snapshot_type
	return frappe.db.get_value(
		"Builder Snapshot",
		filters,
		"data",
		order_by="creation desc",
	)


def get_snapshot_data(snapshot_name) -> dict:
	"""Return the stored `{fieldname: value}` dict for a snapshot."""
	snapshot = frappe.get_doc("Builder Snapshot", snapshot_name)
	return frappe.parse_json(snapshot.data)


def get_versioned_doc(snapshot_name):
	"""Return the referenced doc with this snapshot's captured fields overlaid (unsaved).

	Like `get_doc`, but as the document looked at `snapshot_name` for the captured fields —
	every other field comes from the current doc. If the referenced doc was deleted, the
	captured fields are overlaid onto a fresh doc (non-captured fields are doctype defaults)
	so the version stays resolvable.
	"""
	snapshot = frappe.get_doc("Builder Snapshot", snapshot_name)
	try:
		doc = frappe.get_doc(snapshot.reference_doctype, snapshot.reference_name)
	except frappe.DoesNotExistError:
		doc = frappe.new_doc(snapshot.reference_doctype)
		doc.name = snapshot.reference_name
	for field, value in frappe.parse_json(snapshot.data).items():
		doc.set(field, value)
	return doc


def restore_snapshot(snapshot_name, save=True):
	"""Generic write-back: apply a snapshot's stored fields onto its document.

	Apps that need custom restore semantics (e.g. routing the value into a draft
	field for review) should use `get_versioned_doc` / `get_snapshot_data` and apply
	it themselves rather than calling this.
	"""
	doc = get_versioned_doc(snapshot_name)
	if save:
		doc.save()
	return doc


def prune_snapshots(reference_doctype, reference_name, keep, snapshot_type=None, pinned_in=()):
	"""Delete the oldest snapshots beyond `keep` for a document.

	Optionally restrict pruning to a single `snapshot_type` so that other types
	(e.g. manual checkpoints) are never auto-deleted. `pinned_in` lists the
	`(doctype, field)` pairs that can hold snapshot names. A snapshot named there stays.
	"""
	filters = {"reference_doctype": reference_doctype, "reference_name": reference_name}
	if snapshot_type:
		filters["snapshot_type"] = snapshot_type
	names = frappe.get_all(
		"Builder Snapshot",
		filters=filters,
		order_by="creation desc",
		pluck="name",
	)[keep:]
	pinned = get_pinned_snapshots(names, pinned_in)
	for name in names:
		if name not in pinned:
			frappe.delete_doc("Builder Snapshot", name, ignore_permissions=True)


def get_pinned_snapshots(names: list[str], pinned_in) -> set[str]:
	"""The names in `names` that a value of a `(doctype, field)` pair in `pinned_in` holds."""
	pinned = set()
	if not names:
		return pinned
	for doctype, field in pinned_in:
		values = frappe.get_all(
			doctype, or_filters=[[field, "like", f"%{name}%"] for name in names], pluck=field
		)
		pinned.update(name for name in names if any(name in value for value in values if value))
	return pinned
