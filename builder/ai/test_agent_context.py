from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai.agent.context import ContextProvider, GuideContext
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.context import PageContext
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import ToolRegistry, build_default_registry
from builder.ai.agent.tree import WorkingTree
from builder.ai.agent.workspace import AgentWorkspace
from builder.ai.screen import ScreenContext
from builder.ai.session import page_home


def get_guide(page_id):
	return f"Instructions for {page_id}"


def get_no_context(page_id):
	return None


def hooks(hook, *args, **kwargs):
	if hook == "builder_agent_context":
		return [f"{__name__}.get_guide", f"{__name__}.get_no_context"]
	return []


class AppWorkspace(AgentWorkspace):
	name = "notes"
	guide = "Notes are the app's lists."

	@classmethod
	def get_page_context(cls, page_id):
		return f"Context for {page_id}"


def installed(*workspaces):
	apps = [(f"app_{index}", workspace) for index, workspace in enumerate(workspaces)]
	return patch("builder.ai.agent.workspace.get_app_workspaces", return_value=apps)


class TestAgentContext(UnitTestCase):
	def test_every_installed_workspace_tells_about_the_page_after_the_hooks(self):
		runner = AgentRunner(
			"hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("dashboard"))
		)
		with patch("frappe.get_hooks", side_effect=hooks), installed(AppWorkspace, AgentWorkspace):
			self.assertEqual(
				GuideContext("page-x").text(runner), "Instructions for page-x\n\nContext for page-x"
			)

	def test_the_turn_adds_the_apps_page_context_after_the_homes_context(self):
		workspace = PageWorkspace(ScreenContext(page_home("page-x")))
		runner = AgentRunner("hi", model="m", api_key="k", workspace=workspace)
		provider = runner.context_providers[len(workspace.context_providers)]
		with patch("frappe.get_hooks", side_effect=hooks):
			self.assertEqual(provider.text(runner), "Instructions for page-x")

	def test_a_turn_with_no_page_asks_only_the_hooks(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		with patch("frappe.get_hooks", side_effect=hooks), installed(AppWorkspace):
			self.assertEqual(GuideContext().text(runner), "Instructions for None")

	def test_every_apps_guide_is_in_the_system_prompt_at_every_home(self):
		with installed(AppWorkspace, AgentWorkspace):
			prompts = {
				AgentRunner(
					"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext(home))
				).system_prompt
				for home in (page_home("page-x"), "dashboard")
			}

		self.assertEqual(len(prompts), 1)
		self.assertTrue(
			prompts.pop().endswith(
				"# Installed apps\n\n## app_0\nOpen its workspace with open_workspace('app_0/notes', <target>).\n"
				"Notes are the app's lists."
			)
		)


class Fixed(ContextProvider):
	def __init__(self, value: str):
		self.value = value

	def text(self, turn) -> str:
		return self.value


class TestContextProviders(UnitTestCase):
	def test_the_context_joins_each_providers_text_in_order(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		runner.loop_model = "m"
		runner.context_providers = (Fixed("first"), Fixed(""), Fixed("second"))

		messages = runner.build_messages()

		self.assertIn({"role": "user", "content": "first\n\nsecond"}, messages)


EMPTY = {"blockId": "root", "element": "div", "children": []}


class TestHomePageNudge(IntegrationTestCase):
	"""A site with no home page, whose first page Bob is about to build (each test rolls back)."""

	def setUp(self):
		frappe.db.delete("Builder Page", {"is_template": 0})
		frappe.db.set_single_value("Builder Settings", "home_page", "")
		frappe.db.set_single_value("Website Settings", "home_page", "")

	def nudge(self, root=EMPTY, tools=None) -> str:
		runner = AgentRunner(
			"Build my bakery's site",
			model="m",
			api_key="k",
			workspace=PageWorkspace(ScreenContext(page_home("page-x"))),
			tools=tools,
		)
		runner.workspace.tree = WorkingTree(root)
		return PageContext(runner.workspace).home_page_text(runner)

	def test_the_first_page_of_a_site_without_a_home_page_gets_the_nudge(self):
		self.assertIn("<next>Make this my home page</next>", self.nudge())

	def test_a_site_with_a_home_page_gets_none(self):
		for settings in ("Builder Settings", "Website Settings"):
			with self.subTest(settings):
				frappe.db.set_single_value(settings, "home_page", "home")
				self.assertEqual(self.nudge(), "")
				frappe.db.set_single_value(settings, "home_page", "")

	def test_a_page_with_content_gets_none(self):
		built = {**EMPTY, "children": [{"blockId": "h1abcdefg", "element": "h1", "innerHTML": "Hi"}]}

		self.assertEqual(self.nudge(built), "")

	def test_a_second_page_gets_none(self):
		frappe.get_doc({"doctype": "Builder Page", "page_title": "Older page", "blocks": "[]"}).insert()

		self.assertEqual(self.nudge(), "")

	def test_a_registry_without_set_home_page_gets_none(self):
		default = build_default_registry()
		registry = ToolRegistry()
		registry.extend([default.get(name) for name in default.names() if name != "set_home_page"])

		self.assertEqual(self.nudge(tools=registry), "")
