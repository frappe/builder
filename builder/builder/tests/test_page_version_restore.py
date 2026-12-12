from unittest.mock import patch

import frappe

from builder.builder.tests.test_page_versions import PageVersionTestCase, get_script


class TestPageVersionRestore(PageVersionTestCase):
	def get_changes(self, version: str) -> dict:
		self.page.reload()
		return {change["name"]: change for change in self.page.get_restore_plan(version)}

	def set_script(self, content: str):
		self.script.script = content
		self.script.save()

	def test_nothing_changed_gives_an_empty_plan(self):
		version = self.page.create_manual_snapshot()

		self.assertEqual(self.get_changes(version), {})

	def test_the_plan_lists_a_changed_token_that_the_page_uses(self):
		version = self.page.create_manual_snapshot()
		self.set_token("#dc2626")

		change = self.get_changes(version)[self.token.name]

		self.assertEqual(change["type"], "token")
		self.assertEqual(change["live"]["value"], "#dc2626")
		self.assertEqual(change["version"]["value"], "#2563eb")

	def test_the_plan_skips_a_token_that_the_page_does_not_use(self):
		unused = frappe.get_doc(
			{"doctype": "Builder Token", "token_name": "unused", "value": "#000"}
		).insert()
		version = self.page.create_manual_snapshot()
		unused.value = "#fff"
		unused.save()

		self.assertNotIn(unused.name, self.get_changes(version))

	def test_the_plan_counts_the_other_pages_that_use_a_script(self):
		frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Other",
				"client_scripts": [{"builder_script": self.script.name}],
			}
		).insert()
		version = self.page.create_manual_snapshot()
		self.set_script(".hero { opacity: 0; }")

		self.assertEqual(self.get_changes(version)[self.script.name]["other_pages"], 1)

	def test_restore_for_all_pages_brings_back_shared_documents(self):
		version = self.page.create_manual_snapshot()
		self.set_token("#dc2626")
		self.set_script(".hero { opacity: 0; }")

		self.page.reload()
		self.page.restore_snapshot(version, shared="all_pages")

		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#2563eb")
		self.assertEqual(get_script(self.script.name), ".hero { opacity: 1; }")

	def test_restore_for_all_pages_brings_back_a_deleted_token_with_its_name(self):
		version = self.page.create_manual_snapshot()
		self.token.delete()

		self.page.reload()
		self.page.restore_snapshot(version, shared="all_pages")

		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#2563eb")

	def test_a_page_restore_leaves_shared_documents(self):
		version = self.page.create_manual_snapshot()
		self.set_token("#dc2626")

		self.page.reload()
		self.page.restore_snapshot(version)

		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#dc2626")

	def test_a_restore_can_be_undone(self):
		version = self.page.create_manual_snapshot()
		self.set_token("#dc2626")
		self.page.reload()
		self.page.restore_snapshot(version, shared="all_pages")
		before_restore = frappe.db.get_value(
			"Builder Snapshot", {"reference_name": self.page.name, "snapshot_type": "Auto"}
		)

		self.page.reload()
		self.page.restore_snapshot(before_restore, shared="all_pages")

		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#dc2626")

	def test_a_restore_auto_saves_the_draft_without_a_label(self):
		version = self.page.create_manual_snapshot()
		self.change_page(page_title="Pricing v2")

		self.page.restore_snapshot(version)

		saved = frappe.get_all(
			"Builder Snapshot",
			{"reference_name": self.page.name, "snapshot_type": "Auto"},
			["label", "data"],
		)
		self.assertEqual(len(saved), 1)
		self.assertIsNone(saved[0].label)
		self.assertEqual(frappe.parse_json(saved[0].data)["page_title"], "Pricing v2")

	@patch("builder.builder.doctype.builder_page.builder_page.KEEP_AUTO_SNAPSHOTS", 1)
	def test_a_restore_keeps_only_the_latest_auto_saves(self):
		version = self.page.create_manual_snapshot()
		for title in ("Pricing v2", "Pricing v3"):
			self.change_page(page_title=title)
			self.page.restore_snapshot(version)

		saved = frappe.get_all(
			"Builder Snapshot", {"reference_name": self.page.name, "snapshot_type": "Auto"}, pluck="data"
		)
		self.assertEqual([frappe.parse_json(data)["page_title"] for data in saved], ["Pricing v3"])

	def test_an_unknown_option_fails(self):
		version = self.page.create_manual_snapshot()

		self.assertRaises(frappe.ValidationError, self.page.restore_snapshot, version, shared="everything")
