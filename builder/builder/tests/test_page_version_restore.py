import json
from unittest.mock import patch

import frappe
from frappe.website.serve import get_response_content

from builder.ai.snapshots import AGENT_SNAPSHOT_TYPE, save_revert_snapshot
from builder.builder.doctype.builder_token.builder_token import get_variables_css
from builder.builder.page_versions import get_page_state
from builder.builder.tests.test_page_versions import PageVersionTestCase, get_script, make_root

CAPTURE = "builder.builder.doctype.builder_page.builder_page.capture"


class TestPageVersionRestore(PageVersionTestCase):
	def get_changes(self, version: str) -> dict:
		self.page.reload()
		return {change["name"]: change for change in self.page.get_restore_plan(version)}

	def get_linked_token(self) -> str:
		self.page.reload()
		return frappe.parse_json(self.page.draft_blocks)[0]["baseStyles"]["color"][len("var(--") : -1]

	def restore_token_for_this_page(self, dark_value: str = "", version: str | None = None) -> str:
		"""Restore the token's version for this page only, and give the token the page links."""
		self.token.dark_value = dark_value
		self.token.save()
		version = version or self.page.create_manual_snapshot()
		self.set_token("#dc2626")
		self.page.reload()
		self.page.restore_snapshot(version, shared="this_page")
		return self.get_linked_token()

	def make_token_page(self):
		return frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Other",
				"draft_blocks": json.dumps([make_root(self.token.name)]),
			}
		).insert()

	def make_other_page(self):
		return frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Other",
				"client_scripts": [{"builder_script": self.script.name}],
			}
		).insert()

	def restore_script_for_this_page(self) -> str:
		"""Restore the script's version for this page only, and give the script it links."""
		version = self.page.create_manual_snapshot()
		self.set_script(".hero { opacity: 0; }")
		self.page.reload()
		self.page.restore_snapshot(version, shared="this_page")
		self.page.reload()
		return self.page.client_scripts[0].builder_script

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
		self.make_other_page()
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
	def test_an_ai_or_agent_revert_on_a_live_page_stays_in_the_draft(self, _capture):
		self.page.publish()
		for snapshot_type in ("AI", AGENT_SNAPSHOT_TYPE):
			with self.subTest(snapshot_type=snapshot_type):
				state = get_page_state(self.page.name)
				revert = save_revert_snapshot(self.page.name, state, "Before", snapshot_type)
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

	def test_a_shared_token_restored_for_this_page_becomes_a_restored_copy(self):
		self.make_token_page()

		copy = frappe.get_doc("Builder Token", self.restore_token_for_this_page())

		self.assertEqual(copy.copy_of, self.token.name)
		self.assertEqual(copy.value, "#2563eb")
		self.assertEqual(copy.group, "Restored")
		self.assertRegex(copy.token_name, rf"^{self.token.token_name}-restored-\w{{4}}$")
		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#dc2626")

	def test_a_restored_copy_keeps_its_dark_value(self):
		self.make_token_page()

		copy = self.restore_token_for_this_page(dark_value="#60a5fa")

		self.assertEqual(frappe.db.get_value("Builder Token", copy, "dark_value"), "#60a5fa")

	def test_restoring_the_same_token_version_twice_reuses_the_copy(self):
		self.make_token_page()
		version = self.page.create_manual_snapshot()
		first = self.restore_token_for_this_page(version=version)

		self.assertEqual(self.restore_token_for_this_page(version=version), first)

	def test_a_token_only_this_page_uses_is_restored_in_place(self):
		self.assertEqual(self.restore_token_for_this_page(), self.token.name)
		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#2563eb")

	def test_the_published_page_renders_the_restored_copy(self):
		self.make_token_page()
		copy = self.restore_token_for_this_page()
		with patch("builder.builder.doctype.builder_page.builder_page.capture"):
			self.page.publish()

		self.assertIn(f"var(--{copy})", get_response_content(f"/{self.page.route}"))
		self.assertIn(f"--{copy}: #2563eb", get_variables_css())

	def test_removing_page_overrides_links_the_shared_token_and_deletes_the_copy(self):
		self.make_token_page()
		copy = self.restore_token_for_this_page()

		self.page.reload()
		self.page.remove_page_overrides()

		self.assertEqual(self.get_linked_token(), self.token.name)
		self.assertFalse(frappe.db.exists("Builder Token", copy))

	def test_a_shared_script_restored_for_this_page_becomes_a_hidden_copy(self):
		self.make_other_page()

		linked = self.restore_script_for_this_page()

		copy = frappe.db.get_value(
			"Builder Client Script", linked, ["script", "owner_page", "copy_of"], as_dict=True
		)
		self.assertEqual(
			copy,
			{"script": ".hero { opacity: 1; }", "owner_page": self.page.name, "copy_of": self.script.name},
		)
		self.assertEqual(get_script(self.script.name), ".hero { opacity: 0; }")

	def test_restoring_the_same_version_twice_reuses_the_copy(self):
		self.make_other_page()
		version = self.page.create_manual_snapshot()
		self.set_script(".hero { opacity: 0; }")
		links = []
		for _ in range(2):
			self.page.reload()
			self.page.restore_snapshot(version, shared="this_page")
			self.page.reload()
			links.append(self.page.client_scripts[0].builder_script)

		self.assertEqual(links[0], links[1])
		self.assertNotEqual(links[0], self.script.name)

	def test_a_script_only_this_page_uses_is_restored_in_place(self):
		self.assertEqual(self.restore_script_for_this_page(), self.script.name)
		self.assertEqual(get_script(self.script.name), ".hero { opacity: 1; }")

	def test_removing_page_overrides_links_the_shared_script_and_deletes_the_copy(self):
		self.make_other_page()
		copy = self.restore_script_for_this_page()

		self.page.remove_page_overrides()

		self.page.reload()
		self.assertEqual([row.builder_script for row in self.page.client_scripts], [self.script.name])
		self.assertFalse(frappe.db.exists("Builder Client Script", copy))

	def test_a_restore_unlinks_a_deleted_script_with_a_warning(self):
		version = self.page.create_manual_snapshot()
		self.change_page(client_scripts=[])
		self.script.delete()

		self.page.reload()
		result = self.page.restore_snapshot(version)

		self.page.reload()
		self.assertEqual(self.page.client_scripts, [])
		self.assertTrue(any(self.script.name in warning for warning in result["warnings"]))

	def test_restore_for_all_pages_brings_back_a_deleted_script_and_links_it(self):
		version = self.page.create_manual_snapshot()
		self.change_page(client_scripts=[])
		self.script.delete()

		self.page.reload()
		self.page.restore_snapshot(version, shared="all_pages")

		self.page.reload()
		self.assertEqual([row.builder_script for row in self.page.client_scripts], [self.script.name])
		self.assertEqual(get_script(self.script.name), ".hero { opacity: 1; }")

	def test_a_preview_shows_the_version_token_value_and_changes_nothing(self):
		version = self.page.create_manual_snapshot()
		self.set_token("#dc2626")
		self.page.reload()
		draft = self.page.draft_blocks

		preview = self.page.get_version_preview(version)

		self.assertEqual(frappe.parse_json(preview)[0]["baseStyles"][f"--{self.token.name}"], "#2563eb")
		self.page.reload()
		self.assertEqual(self.page.draft_blocks, draft)
		self.assertEqual(frappe.db.get_value("Builder Token", self.token.name, "value"), "#dc2626")
