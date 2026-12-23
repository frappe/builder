# Copyright (c) 2026, Frappe Technologies Pvt Ltd and contributors
# For license information, please see license.txt

import shutil
import uuid
from pathlib import Path

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_files_path, now

from builder.plugins.constants import (
	APP_PLUGINS_FINGERPRINT_KEY,
	CHECKSUM_PATTERN,
	ENTRY_FILE,
	ICON_PATTERN,
	MAX_README_BYTES,
	PLUGIN_NAME_PATTERN,
	PLUGINS_FOLDER,
	VERSION_PATTERN,
)
from builder.plugins.package import ValidatedPackage

STATE_DOCTYPE = "Builder Plugin State"
KEPT_PREVIOUS_RELEASES = 1


class BuilderPlugin(Document):
	"""One plugin that the editor loads into its own Vue app. Its code runs with the access of each editor user."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		checksum: DF.Data | None
		description: DF.SmallText | None
		enabled: DF.Check
		plugin: DF.Data
		hub_url: DF.Data | None
		icon: DF.Data | None
		install_error: DF.SmallText | None
		install_state: DF.Literal["Installing", "Ready", "Failed"]
		installed_on: DF.Datetime | None
		label: DF.Data | None
		readme: DF.LongText | None
		source: DF.Literal["Hub", "App", "Development", "Bob"]
		source_app: DF.Data | None
		version: DF.Data
	# end: auto-generated types

	def autoname(self):
		# a uuid, and the plugin is looked up by field. The name is also the
		# install directory, so it must hold no separator
		if not self.name:
			self.name = str(uuid.uuid4())

	def before_insert(self):
		self.installed_on = now()

	def validate(self):
		self.validate_identity()
		self.validate_source()
		self.validate_creator()
		self.validate_checksum()
		self.validate_icon()
		self.validate_readme()

	def on_update(self):
		# after the commit, so a rolled back update still finds the release it runs
		frappe.db.after_commit.add(self.delete_old_releases)

	def on_trash(self):
		self.delete_plugin_state()
		# an app plugin may wait for this name, so the next list syncs again
		frappe.cache.delete_value(APP_PLUGINS_FINGERPRINT_KEY)
		# the rows roll back with a failed delete, and files would not
		frappe.db.after_commit.add(self.delete_plugin_files)

	@property
	def install_path(self) -> Path:
		"""Every release of this installation, one folder per checksum."""
		return Path(get_files_path(PLUGINS_FOLDER, self.name))

	@property
	def release_path(self) -> Path | None:
		return self.install_path / self.checksum if self.checksum else None

	def get_file_url(self, file: str | None) -> str | None:
		"""Where the editor gets one of this plugin's files. A new build gets a new URL, so no browser keeps the old one.

		None for no file, such as a package with no icon. The package checks make sure that a
		file the manifest names is in the files.
		"""
		if not file or not self.checksum:
			return None
		if self.source != "App":
			return f"/files/{PLUGINS_FOLDER}/{self.name}/{self.checksum}/{file}"
		from builder.plugins.app_plugins import find_app_plugin

		plugin = find_app_plugin(self.source_app, self.plugin)
		# an app's build changes in place, so the checksum goes in the query
		return f"{plugin.build_url}/{file}?v={self.checksum}" if plugin else None

	@property
	def entry_url(self) -> str | None:
		return self.get_file_url(ENTRY_FILE)

	def validate_identity(self):
		if not PLUGIN_NAME_PATTERN.fullmatch(self.plugin or ""):
			frappe.throw(_("Plugin must read as publisher/name, in lowercase."))
		if not VERSION_PATTERN.fullmatch(self.version or ""):
			frappe.throw(_("Version must hold only letters, digits, dots, plus signs and hyphens."))

	def validate_source(self):
		# hosts that share one editor origin across sites load only Hub and App plugins, and decide by
		# `source`, so a Bob or Development install must not be relabelled after its files are written. The one
		# change allowed is an app's own sync taking over a dev server's row with the app's build
		# (builder.plugins.app_plugins), which marks its save with a flag no request can set.
		if self.is_new() or not self.has_value_changed("source"):
			return
		if (
			frappe.flags.app_plugin_sync
			and self.get_doc_before_save().source == "Development"
			and self.source == "App"
		):
			return
		frappe.throw(_("A plugin's source cannot change after it is installed."))

	def validate_creator(self):
		# a Bob plugin runs only for its owner (installations.is_runnable_for_user), so no one else may change its
		# release or who owns it. Frappe sets the owner on insert from the session user.
		if self.source != "Bob" or self.is_new():
			return
		creator = self.get_doc_before_save().owner
		if self.owner != creator or (
			frappe.session.user != creator
			and (self.has_value_changed("version") or self.has_value_changed("checksum"))
		):
			frappe.throw(
				_("Only the user who made this plugin with Bob can change it."), frappe.PermissionError
			)

	def validate_checksum(self):
		if self.checksum and not CHECKSUM_PATTERN.fullmatch(self.checksum):
			frappe.throw(_("Checksum must be 12 lowercase hex digits."))

	def validate_icon(self):
		if self.icon and not ICON_PATTERN.fullmatch(self.icon):
			frappe.throw(_("Icon must name one SVG file in the install root, such as icon.svg."))

	def validate_readme(self):
		if self.readme and len(self.readme.encode()) > MAX_README_BYTES:
			frappe.throw(_("A README may hold {0} bytes at most.").format(MAX_README_BYTES))

	def apply_package(self, package: ValidatedPackage, checksum: str, origin: dict):
		"""Install this package: fill the row from its manifest and `origin`, save it, and write the files."""
		manifest = package.manifest
		self.update(
			{
				**origin,
				"label": manifest["label"],
				"description": manifest["description"],
				"icon": manifest.get("icon"),
				"version": manifest["version"],
				"checksum": checksum,
				"install_state": "Ready",
				"install_error": None,
			}
		)
		self.save()
		self.write_plugin_files(package.files)

	def write_plugin_files(self, files: dict[str, bytes]):
		"""Write one release to its own folder, keyed by path under the release root.

		The files go to a staging folder that moves into place in one rename. So a
		release folder is always whole, and the checksum names its package, so an
		existing one is reused.
		"""
		release = self.release_path
		if release.is_dir():
			return
		staging = self.install_path / f".staging-{uuid.uuid4().hex}"
		try:
			for relative_path, content in files.items():
				target = staging / relative_path
				target.parent.mkdir(parents=True, exist_ok=True)
				target.write_bytes(content)
			staging.rename(release)
		finally:
			shutil.rmtree(staging, ignore_errors=True)

	@property
	def previous_releases(self) -> list[Path]:
		"""Newest first. A staging folder is not a release yet."""
		if not self.install_path.is_dir():
			return []
		releases = [
			release
			for release in self.install_path.iterdir()
			if release.name != self.checksum and not release.name.startswith(".")
		]
		return sorted(releases, key=lambda release: release.stat().st_mtime, reverse=True)

	def delete_old_releases(self):
		# an open editor tab may still run the previous release and load its chunks lazily
		for release in self.previous_releases[KEPT_PREVIOUS_RELEASES:]:
			shutil.rmtree(release, ignore_errors=True)

	def delete_plugin_files(self):
		shutil.rmtree(self.install_path, ignore_errors=True)

	def delete_plugin_state(self):
		"""A state row Links to this record, so Frappe refuses the delete while one stands.

		One query for every user's row. A state row has no hooks, files or versions to clear.
		"""
		frappe.db.delete(STATE_DOCTYPE, {"installation": self.name})
