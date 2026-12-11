import sys
from unittest.mock import patch

import frappe
from frappe.client import set_value
from frappe.tests import IntegrationTestCase

from builder.www._builder import get_context, get_editor_boot

CLOUD_SETTINGS = "frappe.integrations.frappe_providers.cloud_settings"


class TestEditorPage(IntegrationTestCase):
	def editor_context(self, dev_server: int) -> frappe._dict:
		context = frappe._dict()
		with patch.object(frappe, "_dev_server", dev_server), patch("builder.www._builder.capture"):
			get_context(context)
		return context

	def test_socketio_port_is_given_only_to_bench_start(self):
		with patch.dict(frappe.local.conf, socketio_port=9123):
			self.assertEqual(self.editor_context(dev_server=1).socketio_port, 9123)
			# behind a proxy socket.io shares the page's origin, so a port would bypass the proxy
			self.assertNotIn("socketio_port", self.editor_context(dev_server=0))

	def test_builder_path_comes_from_the_current_site(self):
		with patch.dict(frappe.local.conf, builder_path="studio"):
			self.assertEqual(self.editor_context(dev_server=0).builder_path, "studio")

	def test_boot_carries_the_cloud_settings_context(self):
		with patch(f"{CLOUD_SETTINGS}.get_boot_context", return_value={"enabled": True}):
			self.assertEqual(self.editor_context(dev_server=0).boot["cloud_settings"], {"enabled": True})

	def test_boot_says_whether_the_persona_survey_is_done(self):
		# the survey saves its flag this way, and the next page load must see it
		was_done = frappe.db.get_single_value("Builder Settings", "persona_survey_done")
		self.addCleanup(set_value, "Builder Settings", "Builder Settings", "persona_survey_done", was_done)
		for done in (0, 1):
			set_value("Builder Settings", "Builder Settings", "persona_survey_done", done)
			self.assertIs(self.editor_context(dev_server=0).boot["persona_survey_done"], bool(done))

	def test_the_editor_opens_on_a_frappe_without_cloud_settings(self):
		# a None entry makes the import fail, as it does on frappe v15
		with patch.dict(sys.modules, {CLOUD_SETTINGS: None}):
			self.assertEqual(self.editor_context(dev_server=0).boot["cloud_settings"], {"enabled": False})

	def test_editor_boot_merges_the_hooks_in_order(self):
		boots = {
			"app_a.boot": lambda: {"mount": "/s/a", "live_origin": "http://a.example"},
			"app_b.boot": lambda: {"live_origin": "http://b.example"},
		}
		with (
			patch.object(frappe, "get_hooks", return_value=list(boots)),
			patch.object(frappe, "get_attr", side_effect=boots.get),
		):
			self.assertEqual(get_editor_boot(), {"mount": "/s/a", "live_origin": "http://b.example"})

	def test_editor_context_carries_the_boot(self):
		with patch("builder.www._builder.get_editor_boot", return_value={"mount": "/s/a"}):
			self.assertEqual(self.editor_context(dev_server=0).fp, {"mount": "/s/a"})
		# with no hosting app the boot is empty, so the shell changes nothing
		with patch.object(frappe, "get_hooks", return_value=[]):
			self.assertEqual(get_editor_boot(), {})
