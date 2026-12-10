# Copyright (c) 2026, Frappe Technologies Pvt Ltd and contributors
# For license information, please see license.txt

"""Restores the shared documents that a page version pins: tokens and scripts.

Other pages use these documents too, so the editor first shows the changes from
`PageVersionRestore.changes` and lets the user choose what a restore changes.
"""

from functools import cached_property

import frappe

from builder.builder.doctype.builder_snapshot.builder_snapshot import get_snapshot_data
from builder.builder.doctype.builder_token.builder_token import get_token_css_value
from builder.builder.page_versions import (
	SCRIPT_VERSION_FIELDS,
	get_script_data,
	get_tokens_data,
	restore_scripts,
)
from builder.utils import compact_json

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
		return [
			self.make_change(
				"token",
				name,
				token["token_name"],
				self.live_tokens.get(name),
				token,
				self.count_pages(f"--{name}"),
			)
			for name, token in self.changed_tokens.items()
		]

	@cached_property
	def changed_tokens(self) -> dict:
		"""The version's state of each pinned token whose live state differs."""
		if not self.pins:
			return {}
		return {name: token for name, token in self.tokens.items() if self.live_tokens.get(name) != token}

	@property
	def token_overrides(self) -> dict:
		"""Root block styles that give the page the version's value of each changed token."""
		return {
			f"--{name}": get_token_css_value(token["value"], token["dark_value"])
			for name, token in self.changed_tokens.items()
		}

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
	def live_tokens(self) -> dict:
		return get_tokens_data(list(self.tokens))

	@cached_property
	def scripts(self) -> dict:
		return {name: get_snapshot_data(version) for name, version in self.pins["scripts"].items()}

	def restore_for_all_pages(self) -> None:
		"""Write the version's state of each changed shared document. Every page that uses it changes."""
		restore = {"token": restore_token, "script": restore_script}
		for change in self.changes:
			restore[change["type"]](change["name"], change["version"])

	def restore_for_this_page(self, page) -> None:
		"""Give only `page` the version's tokens and scripts. Other pages keep the live ones.

		A changed token or script that other pages use becomes a copy that the page links.
		One that no other page uses, or that was deleted, is restored in place."""
		for change in self.changes:
			if change["type"] == "token":
				self.restore_token_for_this_page(page, change)
			elif change["type"] == "script":
				relink_script(page, change["name"], self.restore_script_for_this_page(change))

	def restore_token_for_this_page(self, page, change: dict) -> None:
		if change["live"] is None or not change["other_pages"]:
			restore_token(change["name"], change["version"])
		elif page.draft_blocks:
			copy = get_token_copy(change["name"], change["version"])
			page.draft_blocks = relink_token(page.draft_blocks, change["name"], copy)

	def add_token_overrides(self, blocks: str) -> str:
		"""Set the version's value of each changed token on the root block, for a preview that writes nothing."""
		overrides = self.token_overrides
		return update_root_styles(blocks, lambda styles: styles.update(overrides))

	def restore_script_for_this_page(self, change: dict) -> str:
		if change["live"] is None or not change["other_pages"]:
			restore_script(change["name"], change["version"])
			return change["name"]
		return get_script_copy(change["name"], self.page_name, change["version"])


def get_script_copy(original: str, page_name: str, script: dict) -> str:
	"""A copy of `original` with the version's content, linked only by `page_name`. Reuses a copy with the same content."""
	values = {
		"copy_of": original,
		"owner_page": page_name,
		"script": script.get("script"),
		"script_type": script.get("script_type"),
	}
	if existing := frappe.db.get_value("Builder Client Script", values, "name"):
		return existing
	copy = frappe.get_doc({"doctype": "Builder Client Script", **values})
	return copy.insert(ignore_permissions=True, set_name=f"{original}-{frappe.generate_hash(length=5)}").name


def relink_script(page, old_name: str, new_name: str) -> None:
	for row in page.client_scripts:
		if row.builder_script == old_name:
			row.builder_script = new_name


def link_original_scripts(page) -> list[str]:
	"""Link the shared scripts again in place of this page's copies. Returns the names of the copies."""
	if not page.client_scripts:
		return []
	copies = frappe.get_all(
		"Builder Client Script",
		filters={
			"owner_page": page.name,
			"name": ["in", [row.builder_script for row in page.client_scripts]],
		},
		fields=["name", "copy_of"],
	)
	for copy in copies:
		if copy.copy_of and frappe.db.exists("Builder Client Script", copy.copy_of):
			relink_script(page, copy.name, copy.copy_of)
	return [copy.name for copy in copies]


def delete_unlinked_copies(names: list[str]) -> None:
	for name in names:
		if not frappe.db.exists("Builder Page Client Script", {"builder_script": name}):
			frappe.delete_doc("Builder Client Script", name, ignore_permissions=True)


def update_root_styles(blocks: str, update) -> str:
	parsed = frappe.parse_json(blocks)
	update(parsed[0].setdefault("baseStyles", {}))
	return compact_json(parsed)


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
