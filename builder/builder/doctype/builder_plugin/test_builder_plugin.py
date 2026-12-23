# Copyright (c) 2026, Frappe Technologies Pvt Ltd and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from builder.builder.tests.plugin_fixtures import (
	drop_installations,
	make_installation,
	make_user,
	write_entry,
)

PLUGIN = "acme/released"


class TestBuilderPlugin(IntegrationTestCase):
	def setUp(self):
		drop_installations(PLUGIN)
		self.addCleanup(drop_installations, PLUGIN)

	def release(self, installation, checksum: str, entry: str):
		installation.checksum = checksum
		write_entry(installation, entry)
		installation.save()
		frappe.db.after_commit.run()

	def test_each_release_has_its_own_folder_and_url(self):
		installation = make_installation(PLUGIN, checksum="00000000000a", entry="// 1")
		first = installation.release_path

		self.release(installation, "00000000000b", "// 2")

		self.assertEqual((installation.release_path / "main.js").read_text(), "// 2")
		self.assertTrue(installation.entry_url.endswith("/00000000000b/main.js"))
		self.assertTrue(first.is_dir(), "an open tab still runs the previous release")

		self.release(installation, "00000000000c", "// 3")
		self.assertFalse(first.is_dir())

	def test_a_checksum_must_not_leave_the_install_folder(self):
		installation = make_installation(PLUGIN)
		for checksum in ("../..", "0123456789ab\n"):
			installation.checksum = checksum
			with self.subTest(checksum=checksum), self.assertRaises(frappe.ValidationError):
				installation.save()

	def test_the_source_cannot_change_after_install(self):
		installation = make_installation(PLUGIN, source="Bob")

		installation.source = "Hub"
		with self.assertRaises(frappe.ValidationError):
			installation.save()

	def test_only_the_creator_can_release_a_bob_plugin(self):
		installation = make_installation(PLUGIN, source="Bob")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(make_user())

		installation.checksum = "00000000000b"
		with self.assertRaises(frappe.PermissionError):
			installation.save()

		installation.reload()
		installation.enabled = 0
		installation.save()

	def test_no_one_can_change_who_owns_a_bob_plugin(self):
		installation = make_installation(PLUGIN, source="Bob")

		installation.owner = make_user()
		with self.assertRaises(frappe.PermissionError):
			installation.save()

	def test_a_dev_row_becomes_an_app_plugin_only_through_the_app_sync(self):
		# builder.plugins.app_plugins takes over a dev server's row with the app's build; a plain save cannot
		installation = make_installation(PLUGIN, source="Development", version="0.0.0-dev")
		installation.source = "App"
		with self.assertRaisesRegex(frappe.ValidationError, "cannot change"):
			installation.save()

	def test_a_delete_removes_the_files_after_the_commit(self):
		installation = make_installation(PLUGIN, entry="// 1")

		installation.delete()
		frappe.db.after_commit.run()

		self.assertFalse(installation.install_path.exists())
