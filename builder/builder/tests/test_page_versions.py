import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.snapshots import save_revert_snapshot
from builder.builder.doctype.builder_snapshot.builder_snapshot import get_snapshot_data
from builder.builder.page_versions import get_page_state, save_page_version


def make_root(token: str) -> dict:
	return {
		"blockId": "root",
		"element": "div",
		"originalElement": "body",
		"baseStyles": {"color": f"var(--{token})"},
		"children": [],
	}


def make_script(content: str):
	return frappe.get_doc(
		{"doctype": "Builder Client Script", "script_type": "CSS", "script": content}
	).insert()


def get_version(snapshot: str) -> dict:
	return frappe.parse_json(frappe.db.get_value("Builder Snapshot", snapshot, "data"))


def get_script(name: str) -> str:
	return frappe.db.get_value("Builder Client Script", name, "script")


class PageVersionTestCase(IntegrationTestCase):
	"""A page whose blocks use a token and which links a client script."""

	def setUp(self):
		# the bench worker would render the preview from committed data and cache stale token CSS
		preview = patch("builder.builder.doctype.builder_page.builder_page.BuilderPage.enqueue_preview_image")
		preview.start()
		self.addCleanup(preview.stop)
		tag = frappe.generate_hash(length=6)
		self.token = frappe.get_doc(
			{"doctype": "Builder Token", "token_name": f"primary-{tag}", "value": "#2563eb"}
		).insert()
		self.script = make_script(".hero { opacity: 1; }")
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Pricing",
				"route": f"pricing-{tag}",
				"head_html": "<meta name='theme' content='blue'>",
				"draft_blocks": json.dumps([make_root(self.token.name)]),
				"client_scripts": [{"builder_script": self.script.name}],
			}
		).insert()

	def change_page(self, **values):
		self.page.reload()
		self.page.update(values)
		self.page.save()

	def set_token(self, value: str):
		self.token.value = value
		self.token.save()


class TestPageVersions(PageVersionTestCase):
	def test_a_version_keeps_page_fields_and_pins_shared_documents(self):
		data = get_version(self.page.create_manual_snapshot())

		self.assertEqual(data["page_title"], "Pricing")
		self.assertEqual(data["head_html"], "<meta name='theme' content='blue'>")
		self.assertEqual(data["client_scripts"], [{"builder_script": self.script.name}])
		pins = data["_dependencies"]
		token = get_snapshot_data(pins["tokens"][self.token.name])
		self.assertEqual(token["value"], "#2563eb")
		self.assertEqual(
			get_snapshot_data(pins["scripts"][self.script.name])["script"], ".hero { opacity: 1; }"
		)
		# site settings and fonts apply to every page, so a version does not track them
		self.assertEqual(set(pins), {"tokens", "scripts"})

	def test_a_version_pins_only_the_tokens_the_page_uses(self):
		frappe.get_doc({"doctype": "Builder Token", "token_name": "unused", "value": "#000000"}).insert()

		pins = get_version(self.page.create_manual_snapshot())["_dependencies"]

		self.assertEqual(list(pins["tokens"]), [self.token.name])

	def test_publish_saves_a_version_with_pins(self):
		with patch("builder.builder.doctype.builder_page.builder_page.capture"):
			self.page.publish()

		snapshot = frappe.db.get_value(
			"Builder Snapshot", {"reference_name": self.page.name, "snapshot_type": "Publish"}
		)
		self.assertIn(self.token.name, get_version(snapshot)["_dependencies"]["tokens"])

	def test_a_save_locks_the_page_before_it_reads_it(self):
		events = []
		get_value = frappe.db.get_value

		def record_lock(*args, **kwargs):
			if kwargs.get("for_update"):
				events.append("lock")
			return get_value(*args, **kwargs)

		with (
			patch.object(frappe.db, "get_value", side_effect=record_lock),
			patch(
				"builder.builder.page_versions.get_page_state", side_effect=lambda name: events.append("read")
			),
		):
			save_page_version(self.page.name, "Manual")

		self.assertEqual(events, ["lock", "read"])

	def test_unchanged_shared_documents_keep_their_versions(self):
		first = get_version(self.page.create_manual_snapshot())["_dependencies"]
		self.change_page(page_title="Pricing plans")

		second = get_version(self.page.create_manual_snapshot())["_dependencies"]

		self.assertEqual(first, second)

	def test_a_changed_token_gets_a_new_token_version(self):
		first = get_version(self.page.create_manual_snapshot())["_dependencies"]
		self.set_token("#dc2626")

		second = get_version(self.page.create_manual_snapshot())["_dependencies"]

		self.assertNotEqual(first["tokens"], second["tokens"])
		self.assertEqual(first["scripts"], second["scripts"])

	def test_restore_brings_back_page_fields_and_script_links(self):
		version = self.page.create_manual_snapshot()
		self.change_page(page_title="Changed", head_html="", client_scripts=[])
		self.script.script = ".hero { opacity: 0; }"
		self.script.save()

		self.page.reload()
		self.page.restore_snapshot(version)

		self.page.reload()
		self.assertEqual(self.page.page_title, "Pricing")
		self.assertEqual(self.page.head_html, "<meta name='theme' content='blue'>")
		self.assertEqual([row.builder_script for row in self.page.client_scripts], [self.script.name])
		# a page restore leaves shared scripts as they are
		self.assertEqual(get_script(self.script.name), ".hero { opacity: 0; }")

	def test_an_ai_revert_restores_script_content(self):
		state = get_page_state(self.page.name)
		self.script.script = ".hero { opacity: 0; }"
		self.script.save()
		snapshot = save_revert_snapshot(self.page.name, state)

		self.page.reload()
		self.page.restore_snapshot(snapshot)

		self.assertEqual(get_script(self.script.name), ".hero { opacity: 1; }")

	def test_a_token_version_stays_while_a_page_version_pins_it(self):
		first = self.page.create_manual_snapshot()
		token = get_version(first)["_dependencies"]["tokens"][self.token.name]
		self.change_page(page_title="Pricing plans")
		self.page.create_manual_snapshot()
		self.set_token("#dc2626")
		self.page.create_manual_snapshot()

		frappe.delete_doc("Builder Snapshot", first)

		self.assertTrue(frappe.db.exists("Builder Snapshot", token))

	def test_a_token_version_goes_with_the_last_page_version_that_pins_it(self):
		first = self.page.create_manual_snapshot()
		token = get_version(first)["_dependencies"]["tokens"][self.token.name]
		self.set_token("#dc2626")
		self.page.create_manual_snapshot()

		frappe.delete_doc("Builder Snapshot", first)

		self.assertFalse(frappe.db.exists("Builder Snapshot", token))

	def test_the_latest_token_version_stays(self):
		first = self.page.create_manual_snapshot()
		token = get_version(first)["_dependencies"]["tokens"][self.token.name]

		frappe.delete_doc("Builder Snapshot", first)

		self.assertTrue(frappe.db.exists("Builder Snapshot", token))
