import json
from unittest.mock import patch

import frappe

from builder.ai.snapshots import save_revert_snapshot
from builder.builder.page_versions import get_page_state
from builder.builder.tests.test_page_versions import PageVersionTestCase, get_script, make_root

CAPTURE = "builder.builder.doctype.builder_page.builder_page.capture"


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

	def change_blocks(self):
		self.change_page(draft_blocks=json.dumps([make_root("other")]))

	def count_publish_versions(self) -> int:
		return frappe.db.count(
			"Builder Snapshot", {"reference_name": self.page.name, "snapshot_type": "Publish"}
		)

	@patch(CAPTURE)
	def test_a_restore_on_a_live_page_publishes_the_version(self, _capture):
		version = self.page.create_manual_snapshot()
		self.change_blocks()
		self.page.publish()

		self.page.restore_snapshot(version)

		self.page.reload()
		self.assertTrue(self.page.published)
		self.assertIsNone(self.page.draft_blocks)
		self.assertIn(self.token.name, self.page.blocks)
		self.assertEqual(self.count_publish_versions(), 2)

	@patch(CAPTURE)
	def test_a_restore_on_a_staging_page_goes_to_staging(self, _capture):
		version = self.page.create_manual_snapshot()
		self.change_blocks()
		self.page.publish_to_staging()

		self.page.restore_snapshot(version)

		self.page.reload()
		self.assertFalse(self.page.published)
		self.assertIsNone(self.page.draft_blocks)
		self.assertIn(self.token.name, self.page.blocks)

	def test_a_restore_on_a_draft_page_stays_in_the_draft(self):
		version = self.page.create_manual_snapshot()
		self.change_blocks()

		self.page.restore_snapshot(version)

		self.page.reload()
		self.assertFalse(self.page.published or self.page.staging)
		self.assertIn(self.token.name, self.page.draft_blocks)

	@patch(CAPTURE)
	def test_an_ai_revert_on_a_live_page_stays_in_the_draft(self, _capture):
		self.page.publish()
		revert = save_revert_snapshot(self.page.name, get_page_state(self.page.name))
		self.change_blocks()

		self.page.restore_snapshot(revert)

		self.page.reload()
		self.assertIn(self.token.name, self.page.draft_blocks)
		self.assertEqual(self.count_publish_versions(), 1)

	def test_the_plan_lists_tokens_by_type_then_name_and_scripts_last(self):
		second = frappe.get_doc(
			{"doctype": "Builder Token", "token_name": "accent", "value": "#111111"}
		).insert()
		radius = frappe.get_doc(
			{"doctype": "Builder Token", "token_name": "radius", "type": "Dimension", "value": "4px"}
		).insert()
		root = make_root(self.token.name)
		root["baseStyles"].update(
			{"background": f"var(--{second.name})", "borderRadius": f"var(--{radius.name})"}
		)
		self.change_page(draft_blocks=json.dumps([root]))
		version = self.page.create_manual_snapshot()
		for token, value in ((self.token, "#dc2626"), (second, "#222222"), (radius, "8px")):
			token.reload()
			token.value = value
			token.save()
		self.set_script(".hero { opacity: 0; }")

		self.page.reload()
		labels = [change["label"] for change in self.page.get_restore_plan(version)]

		self.assertEqual(labels, ["accent", self.token.token_name, "radius", self.script.name])

	def test_an_unknown_option_fails(self):
		version = self.page.create_manual_snapshot()

		self.assertRaises(frappe.ValidationError, self.page.restore_snapshot, version, shared="everything")
