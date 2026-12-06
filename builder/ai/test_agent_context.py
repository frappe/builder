from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.tree import WorkingTree


def get_app_context(page_id):
	return f"Instructions for {page_id}"


def get_no_context(page_id):
	return None


def hooks(hook, *args, **kwargs):
	if hook == "builder_agent_context":
		return [f"{__name__}.get_app_context", f"{__name__}.get_no_context"]
	return []


class TestAgentContext(FrappeTestCase):
	def test_apps_add_instructions_for_the_open_page(self):
		runner = AgentRunner("hi", model="m", api_key="k", page_id="page-x")
		with patch("frappe.get_hooks", side_effect=hooks):
			self.assertEqual(runner.build_agent_context(), "Instructions for page-x")

	def test_no_open_page_means_no_app_instructions(self):
		runner = AgentRunner("hi", model="m", api_key="k")
		with patch("frappe.get_hooks", side_effect=hooks):
			self.assertEqual(runner.build_agent_context(), "")


EMPTY = {"blockId": "root", "element": "div", "children": []}


class TestHomePageNudge(FrappeTestCase):
	"""A site with no home page, whose first page Bob is about to build (each test rolls back)."""

	def setUp(self):
		frappe.db.delete("Builder Page", {"is_template": 0})
		frappe.db.set_single_value("Builder Settings", "home_page", "")
		frappe.db.set_single_value("Website Settings", "home_page", "")

	def runner_on(self, root=EMPTY):
		runner = AgentRunner("Build my bakery's site", model="m", api_key="k", page_id="page-x")
		runner.tree = WorkingTree(root)
		return runner

	def test_the_first_page_of_a_site_without_a_home_page_gets_the_nudge(self):
		out = self.runner_on().build_home_page_context()

		self.assertIn("<next>Make this my home page</next>", out)

	def test_a_site_with_a_home_page_gets_none(self):
		for settings in ("Builder Settings", "Website Settings"):
			with self.subTest(settings):
				frappe.db.set_single_value(settings, "home_page", "home")
				self.assertEqual(self.runner_on().build_home_page_context(), "")
				frappe.db.set_single_value(settings, "home_page", "")

	def test_a_page_with_content_gets_none(self):
		built = {**EMPTY, "children": [{"blockId": "h1abcdefg", "element": "h1", "innerHTML": "Hi"}]}

		self.assertEqual(self.runner_on(built).build_home_page_context(), "")

	def test_a_second_page_gets_none(self):
		frappe.get_doc({"doctype": "Builder Page", "page_title": "Older page", "blocks": "[]"}).insert()

		self.assertEqual(self.runner_on().build_home_page_context(), "")

	def test_a_host_without_set_home_page_gets_none(self):
		runner = self.runner_on()
		runner.registry.keep_only(set(runner.registry.names()) - {"set_home_page"})

		self.assertEqual(runner.build_home_page_context(), "")
