from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.workspace import Workspace, get_workspace_class
from builder.ai.session import AISession
from builder.ai.test_page_changes import ScriptedModel


class CollectionWorkspace(PageWorkspace):
	"""A plugin's workspace with page work, which keeps Bob off other pages."""

	def screen_text(self) -> str:
		return f"The user is editing the entry '{self.context['entry']}' of the {self.home} collection."

	def is_available(self, tool) -> bool:
		return tool.name not in ("work_on_page", "edit_other_page") and super().is_available(tool)


class NotesWorkspace(Workspace):
	"""A plugin's workspace with no page work."""

	def screen_text(self) -> str:
		return "The user reads their notes."


real_get_hooks = frappe.get_hooks


def hooks(hook, *args, **kwargs):
	if hook == "builder_agent_workspaces":
		return {
			"notes": [f"{__name__}.NotesWorkspace"],
			"collection": [f"{__name__}.CollectionWorkspace"],
		}
	return real_get_hooks(hook, *args, **kwargs)


class TestPluginWorkspace(IntegrationTestCase):
	def runner(self, workspace) -> AgentRunner:
		return AgentRunner("hi", model="m", api_key="k", workspace=workspace)

	def test_a_plugin_home_gets_the_plugin_workspace(self):
		with patch("frappe.get_hooks", side_effect=hooks):
			workspace = get_workspace_class("notes:1")("notes:1", context={"tab": "drafts"})

		self.assertIsInstance(workspace, NotesWorkspace)
		self.assertEqual((workspace.channel, workspace.context), ("notes:1", {"tab": "drafts"}))

	def test_the_plugin_tells_bob_about_the_screen(self):
		runner = self.runner(NotesWorkspace("notes:1"))

		texts = [provider.text(runner) for provider in runner.context_providers]

		self.assertIn("The user reads their notes.", texts)

	def test_a_screen_with_no_words_of_its_own_goes_to_bob_as_json(self):
		workspace = Workspace("notes:1", context={"tab": "drafts"})

		self.assertIn('"tab": "drafts"', workspace.screen_text())
		self.assertEqual(Workspace("notes:1").screen_text(), "")

	def test_a_plugin_page_workspace_starts_with_no_page(self):
		with patch("frappe.get_hooks", side_effect=hooks):
			workspace = get_workspace_class("collection:blog")("collection:blog", context={"entry": "hi"})

		self.assertIsInstance(workspace, CollectionWorkspace)
		self.assertEqual((workspace.channel, workspace.page_id), ("collection:blog", None))

	def test_the_plugin_decides_the_tools_bob_gets(self):
		plugin = self.runner(CollectionWorkspace("collection:blog"))
		dashboard = self.runner(PageWorkspace("dashboard"))
		hidden = plugin.registry.unavailable(plugin)
		offered = dashboard.registry.unavailable(dashboard)

		self.assertTrue({"work_on_page", "edit_other_page", "edit_page"} <= hidden)
		self.assertFalse({"work_on_page", "edit_other_page"} & offered)

	def test_a_plugin_with_no_page_work_gets_no_page_tools(self):
		runner = self.runner(NotesWorkspace("notes:1"))
		hidden = runner.registry.unavailable(runner)

		page_tools = {"read_page", "create_page", "edit_other_page", "work_on_page", "set_page_script"}
		self.assertTrue(page_tools <= hidden)
		self.assertFalse({"run_python", "query_records", "remember"} & hidden)

	def test_a_turn_runs_on_a_plugin_workspace_with_no_pages(self):
		session_id = AISession.create({"home": "notes:1"}).name
		runner = AgentRunner("hi", "m", "k", workspace=NotesWorkspace("notes:1"), session_id=session_id)
		model = ScriptedModel("Hello.")
		sent = []

		def complete(model_name, messages, *args, **kwargs):
			sent.append(messages)
			return model()

		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
			# the turn commits every round; patched out so the test's rollback removes the chat
			patch.object(frappe.db, "commit"),
		):
			runner.run()

		context = next(m["content"] for m in sent[0] if "The user reads their notes." in str(m["content"]))
		self.assertNotIn("No page is open", context)
		self.assertEqual(AISession.get(session_id).get_messages()[-1]["content"], "Hello.")
