from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.workspace import get_workspace_class


class CollectionWorkspace(PageWorkspace):
	"""A plugin's workspace: it tells Bob about its screen, and keeps him off the pages."""

	def screen_text(self) -> str:
		return f"The user is editing the entry '{self.context['entry']}' of the {self.home} collection."

	def is_available(self, tool) -> bool:
		return tool.name not in ("work_on_page", "edit_other_page") and super().is_available(tool)


real_get_hooks = frappe.get_hooks


def hooks(hook, *args, **kwargs):
	if hook == "builder_agent_workspaces":
		return {"collection": [f"{__name__}.CollectionWorkspace"]}
	return real_get_hooks(hook, *args, **kwargs)


class TestPluginWorkspace(FrappeTestCase):
	def runner(self, workspace) -> AgentRunner:
		return AgentRunner("hi", model="m", api_key="k", workspace=workspace)

	def test_a_plugin_home_gets_the_plugin_workspace(self):
		with patch("frappe.get_hooks", side_effect=hooks):
			workspace = get_workspace_class("collection:blog")("collection:blog", context={"entry": "hi"})

		self.assertIsInstance(workspace, CollectionWorkspace)
		self.assertEqual((workspace.channel, workspace.page_id), ("collection:blog", None))

	def test_the_plugin_tells_bob_about_the_screen(self):
		runner = self.runner(CollectionWorkspace("collection:blog", context={"entry": "hello-world"}))

		texts = [provider.text(runner) for provider in runner.context_providers]

		self.assertIn("The user is editing the entry 'hello-world' of the collection:blog collection.", texts)

	def test_a_screen_with_no_words_of_its_own_goes_to_bob_as_json(self):
		workspace = PageWorkspace("dashboard", context={"tab": "drafts"})

		self.assertIn('"tab": "drafts"', workspace.screen_text())
		self.assertEqual(PageWorkspace("dashboard").screen_text(), "")

	def test_the_plugin_decides_the_tools_bob_gets(self):
		plugin = self.runner(CollectionWorkspace("collection:blog"))
		dashboard = self.runner(PageWorkspace("dashboard"))
		hidden = plugin.registry.unavailable(plugin)
		offered = dashboard.registry.unavailable(dashboard)

		self.assertTrue({"work_on_page", "edit_other_page", "edit_page"} <= hidden)
		self.assertFalse({"work_on_page", "edit_other_page"} & offered)
