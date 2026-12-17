# Copyright (c) 2026, Frappe Technologies Pvt Ltd and contributors
# For license information, please see license.txt

"""Page versions that keep everything a page needs to render as it did.

A page version copies the fields that the page owns. Tokens and client scripts are
shared with other pages, so the version pins a snapshot of each one that the page
uses under `_dependencies`, as blocks pin component versions.

A version tracks only what a restore can give back to one page. Site settings and
uploaded fonts apply to every page, so their own history covers them.
"""

import re

import frappe

from builder.builder.component_versions import pin_components_in_page_data
from builder.builder.doctype.builder_snapshot.builder_snapshot import (
	ensure_snapshot,
	get_pinned_snapshots,
	get_snapshot_data,
	take_snapshot,
)
from builder.utils import compact_json

TOKEN_VERSION_TYPE = "Token Version"
SCRIPT_VERSION_TYPE = "Script Version"

# Page fields a version restores, besides the blocks and the client script links
PAGE_VERSION_FIELDS = [
	"page_data_script",
	"page_title",
	"meta_description",
	"meta_image",
	"canonical_url",
	"favicon",
	"language",
	"head_html",
	"body_html",
]
TOKEN_VERSION_FIELDS = ["token_name", "type", "value", "dark_value", "group"]
# owner_page and copy_of keep a page-only copy hidden when a restore brings it back
SCRIPT_VERSION_FIELDS = ["script", "script_type", "owner_page", "copy_of"]
# Tokens that only a component uses are in its blocks, not the page's: a page restore cannot change them
TOKEN_REFERENCE = re.compile(r"var\(--([\w-]+)")
# Only page versions pin token and script versions
DEPENDENCY_VERSION_PINNED_IN = (("Builder Snapshot", "data"),)


def save_page_version(page_name: str, snapshot_type: str, label=None) -> str | None:
	"""Store the page's version. Returns None for an empty page, or when it matches the latest one of `snapshot_type`."""
	# lock before the read, so concurrent saves read and store the page in turn
	frappe.db.get_value("Builder Page", page_name, "name", for_update=True)
	if state := get_page_state(page_name):
		return take_snapshot("Builder Page", page_name, pin_page_version_data(state), label, snapshot_type)


def get_page_state(page_name: str) -> dict | None:
	"""The draft, else the live blocks, with the page's fields and a copy of each shared document
	it uses. None for an empty page. Writes nothing; `pin_page_version_data` stores the copies."""
	page = frappe.get_doc("Builder Page", page_name)
	blocks_field = "draft_blocks" if page.draft_blocks else "blocks"
	if not page.get(blocks_field):
		return None
	state = {field: page.get(field) for field in (blocks_field, *PAGE_VERSION_FIELDS)}
	# always kept, even when empty, so a restore unlinks scripts added after the version
	state["client_scripts"] = [
		{"builder_script": row.builder_script} for row in page.client_scripts if row.builder_script
	]
	state["_dependencies"] = get_dependency_data(state)
	return state


def get_dependency_data(state: dict) -> dict:
	scripts = {
		row["builder_script"]: get_script_data(row["builder_script"]) for row in state["client_scripts"]
	}
	return {
		"tokens": get_tokens_data(sorted(set(TOKEN_REFERENCE.findall(compact_json(state))))),
		"scripts": {name: script for name, script in scripts.items() if script},
	}


def get_tokens_data(names: list[str]) -> dict:
	if not names:
		return {}
	tokens = frappe.get_all(
		"Builder Token",
		filters={"name": ["in", names]},
		fields=["name", *TOKEN_VERSION_FIELDS],
		order_by="name",
	)
	return {token.pop("name"): token for token in tokens}


def get_script_data(name: str) -> dict | None:
	return frappe.db.get_value("Builder Client Script", name, SCRIPT_VERSION_FIELDS, as_dict=True)


def pin_page_version_data(data: dict) -> dict:
	"""Pin component versions in the blocks, and replace each dependency with its snapshot name."""
	data = pin_components_in_page_data(data)
	dependencies = data["_dependencies"]
	data["_dependencies"] = {
		"tokens": pin_versions("Builder Token", dependencies["tokens"], TOKEN_VERSION_TYPE),
		"scripts": pin_versions("Builder Client Script", dependencies["scripts"], SCRIPT_VERSION_TYPE),
	}
	return data


def pin_versions(doctype: str, documents: dict, snapshot_type: str) -> dict:
	return {name: ensure_snapshot(doctype, name, values, snapshot_type) for name, values in documents.items()}


def delete_unpinned_versions(data: dict) -> None:
	"""After a page version is deleted, delete each dependency version that no page version pins.

	The latest version of each document stays, because the next page version reuses it."""
	pins = data.get("_dependencies") or {}
	names = [*(pins.get("tokens") or {}).values(), *(pins.get("scripts") or {}).values()]
	if not names:
		return
	names = frappe.get_all("Builder Snapshot", filters={"name": ["in", names]}, pluck="name")
	pinned = get_pinned_snapshots(names, DEPENDENCY_VERSION_PINNED_IN)
	for name in names:
		if name not in pinned and not is_latest_snapshot(name):
			frappe.delete_doc("Builder Snapshot", name, ignore_permissions=True)


def is_latest_snapshot(name: str) -> bool:
	snapshot = frappe.db.get_value(
		"Builder Snapshot", name, ["reference_doctype", "reference_name", "snapshot_type"], as_dict=True
	)
	latest = frappe.get_all(
		"Builder Snapshot", filters=snapshot, order_by="creation desc", limit=1, pluck="name"
	)
	return latest == [name]


def get_pinned_scripts(data: dict) -> dict:
	"""The content of each client script that a page version pins, by script name."""
	if "_ai_scripts" in data:  # AI versions saved before scripts were pinned
		return data["_ai_scripts"]
	pins = (data.get("_dependencies") or {}).get("scripts") or {}
	return {name: get_snapshot_data(version) for name, version in pins.items()}


def restore_scripts(scripts: dict) -> None:
	for name, content in scripts.items():
		if not frappe.db.exists("Builder Client Script", name):
			continue
		# save through the doc: on_update rebuilds the public file that the page loads
		script = frappe.get_doc("Builder Client Script", name)
		script.update({field: content.get(field) for field in SCRIPT_VERSION_FIELDS})
		script.save(ignore_permissions=True)
