# Copyright (c) 2026, Frappe Technologies Pvt Ltd and contributors
# For license information, please see license.txt

"""Restores the shared documents that a page version pins: tokens and scripts.

Other pages use these documents too, so the editor first shows the changes from
`PageVersionRestore.changes` and lets the user choose what a restore changes.
"""

from functools import cached_property

import frappe

from builder.builder.doctype.builder_snapshot.builder_snapshot import get_snapshot_data
from builder.builder.page_versions import (
	SCRIPT_VERSION_FIELDS,
	get_script_data,
	get_tokens_data,
	restore_scripts,
)

RESTORED_TOKEN_GROUP = "Restored"


class PageVersionRestore:
	def __init__(self, page_name: str, data: dict):
		self.page_name = page_name
		self.pins = data.get("_dependencies") or {}

	@property
	def changes(self) -> list[dict]:
		"""Each shared document the page uses whose live state differs from the version."""
		if not self.pins:
			return []
		tokens = sorted(
			self.get_token_changes(), key=lambda change: (change["version"]["type"], change["label"])
		)
		return [*tokens, *sorted(self.get_script_changes(), key=lambda change: change["label"])]

	def get_token_changes(self) -> list[dict]:
		live = get_tokens_data(list(self.tokens))
		return [
			self.make_change(
				"token", name, token["token_name"], live.get(name), token, self.count_pages(f"--{name}")
			)
			for name, token in self.tokens.items()
			if live.get(name) != token
		]

	def get_script_changes(self) -> list[dict]:
		changes = []
		for name, script in self.scripts.items():
			live = get_script_data(name)
			if live != script:
				changes.append(
					self.make_change("script", name, name, live, script, self.count_script_pages(name))
				)
		return changes

	@staticmethod
	def make_change(change_type: str, name: str, label: str, live, version, other_pages: int) -> dict:
		# `live` is None when the document was deleted after the version
		return {
			"type": change_type,
			"name": name,
			"label": label,
			"live": live,
			"version": version,
			"other_pages": other_pages,
		}

	def count_pages(self, text: str) -> int:
		pages = frappe.get_all(
			"Builder Page",
			filters={"name": ["!=", self.page_name]},
			or_filters={"blocks": ["like", f"%{text}%"], "draft_blocks": ["like", f"%{text}%"]},
			pluck="name",
		)
		return len(pages)

	def count_script_pages(self, name: str) -> int:
		return frappe.db.count(
			"Builder Page Client Script",
			{"builder_script": name, "parenttype": "Builder Page", "parent": ["!=", self.page_name]},
		)

	@cached_property
	def tokens(self) -> dict:
		return {name: get_snapshot_data(version) for name, version in self.pins["tokens"].items()}

	@cached_property
	def scripts(self) -> dict:
		return {name: get_snapshot_data(version) for name, version in self.pins["scripts"].items()}

	def restore_for_all_pages(self) -> None:
		"""Write the version's state of each changed shared document. Every page that uses it changes."""
		restore = {"token": restore_token, "script": restore_script}
		for change in self.changes:
			restore[change["type"]](change["name"], change["version"])

	def restore_for_this_page(self, blocks: str) -> str:
		"""Point the page at a copy of each changed token that other pages use. Other pages keep the live token.

		A changed token that no other page uses, or that was deleted, is restored in place."""
		for change in self.changes:
			if change["type"] != "token":
				continue
			if change["live"] is None or not change["other_pages"]:
				restore_token(change["name"], change["version"])
			else:
				copy = get_token_copy(change["name"], change["version"])
				blocks = relink_token(blocks, change["name"], copy)
		return blocks


def get_token_copy(original: str, token: dict) -> str:
	"""A token with the version's state of `original`, in the Restored group. Reuses a copy with the same values."""
	values = {"copy_of": original, "type": token["type"], "value": token["value"]}
	values["dark_value"] = token["dark_value"] or ["is", "not set"]
	if existing := frappe.db.get_value("Builder Token", values, "name"):
		return existing
	copy = frappe.get_doc(
		{
			"doctype": "Builder Token",
			**token,
			"copy_of": original,
			"group": RESTORED_TOKEN_GROUP,
			"token_name": f"{token['token_name']}-restored-{frappe.generate_hash(length=4)}",
		}
	)
	return copy.insert(ignore_permissions=True).name


def relink_token(blocks: str, old_name: str, new_name: str) -> str:
	# token names are UUIDs, so the text replace cannot match anything else
	return blocks.replace(f"--{old_name}", f"--{new_name}")


def link_original_tokens(blocks: str) -> tuple[str, list[str]]:
	"""Use the shared tokens again in place of the copies that `blocks` use. Returns the blocks and the copies."""
	copies = [
		copy
		for copy in frappe.get_all("Builder Token", {"copy_of": ["is", "set"]}, ["name", "copy_of"])
		if f"--{copy.name}" in blocks
	]
	for copy in copies:
		if frappe.db.exists("Builder Token", copy.copy_of):
			blocks = relink_token(blocks, copy.name, copy.copy_of)
	return blocks, [copy.name for copy in copies]


def delete_unused_token_copies(names: list[str]) -> None:
	for name in names:
		token = frappe.get_doc("Builder Token", name)
		if not token.get_referencing_pages():
			token.delete(ignore_permissions=True)


def restore_token(name: str, token: dict) -> None:
	if frappe.db.exists("Builder Token", name):
		doc = frappe.get_doc("Builder Token", name)
		doc.update(token)
		doc.save(ignore_permissions=True)
	else:
		frappe.get_doc({"doctype": "Builder Token", **token}).insert(ignore_permissions=True, set_name=name)


def restore_script(name: str, script: dict) -> None:
	if frappe.db.exists("Builder Client Script", name):
		restore_scripts({name: script})
	else:
		content = {field: script.get(field) for field in SCRIPT_VERSION_FIELDS}
		frappe.get_doc({"doctype": "Builder Client Script", **content}).insert(
			ignore_permissions=True, set_name=name
		)
