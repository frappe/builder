from types import SimpleNamespace
from unittest.mock import MagicMock, call

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.tools.screen import run_show_screen

ENTRY = "/builder/dashboard/collections/Collection%20Posts/entries/x1"
DESK_FORM = "/desk/todo/x1"


def opened(path: str):
	return call("show_screen", path=path, after_commit=True)


class TestShowScreen(IntegrationTestCase):
	def setUp(self):
		self.ctx = SimpleNamespace(events=MagicMock())

	def test_bob_opens_builder_screens_and_desk_forms_only(self):
		for screen in (ENTRY, DESK_FORM):
			run_show_screen(self.ctx, {"path": screen})
		for refused in (
			"/api/method/frappe.auth.get_logged_user",
			"/builder/../api/method/x",
			"/builder/%2e%2e/api/method/x",
			"/blog/a-live-post",
			"https://example.com/builder",
			"//example.com/builder",
			"/\\example.com/builder",
		):
			self.assertTrue(run_show_screen(self.ctx, {"path": refused}).startswith("FAILED"), refused)

		self.assertEqual(self.ctx.events.emit.call_args_list, [opened(ENTRY), opened(DESK_FORM)])

	def test_bob_opens_a_page_in_the_editor_by_any_name(self):
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Show Screen Test"}).insert()
		self.addCleanup(frappe.delete_doc, "Builder Page", page.name, force=True)

		for name in (page.name, "Show Screen Test"):
			run_show_screen(self.ctx, {"page": name})

		editor = opened(f"/builder/page/{page.name}")
		self.assertEqual(self.ctx.events.emit.call_args_list, [editor, editor])
		self.assertTrue(run_show_screen(self.ctx, {"page": "No Such Page"}).startswith("FAILED"))
