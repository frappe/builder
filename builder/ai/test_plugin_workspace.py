from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.workspace import Workspace, get_workspace_class
from builder.ai.session import AISession
from builder.ai.test_page_changes import ScriptedModel
from builder.builder.tests.plugin_fixtures import make_installation

PLUGIN = "acme/notes"


class TestPluginWorkspace(IntegrationTestCase):
	def setUp(self):
		make_installation(PLUGIN)

	def runner(self, workspace) -> AgentRunner:
		return AgentRunner("hi", model="m", api_key="k", workspace=workspace)

	def test_a_plugin_home_is_named_by_the_plugin(self):
		for home in (PLUGIN, f"{PLUGIN}:drafts"):
			with self.subTest(home=home):
				workspace = get_workspace_class(home)(home, context={"tab": "drafts"})
				self.assertIs(type(workspace), Workspace)
				self.assertEqual((workspace.channel, workspace.context), (home, {"tab": "drafts"}))

	def test_a_home_of_no_enabled_plugin_is_refused(self):
		make_installation("acme/off", enabled=0)
		for home in ("notes:1", "acme/off:1"):
			with self.subTest(home=home), self.assertRaises(frappe.ValidationError):
				get_workspace_class(home)

	def test_the_screen_goes_to_bob_as_json(self):
		workspace = Workspace(PLUGIN, context={"tab": "drafts"})

		self.assertIn('"tab": "drafts"', workspace.screen_text())
		self.assertEqual(Workspace(PLUGIN).screen_text(), "")

	def test_a_plugin_home_gets_no_page_tools(self):
		runner = self.runner(Workspace(PLUGIN))
		hidden = runner.registry.unavailable(runner)

		page_tools = {"read_page", "create_page", "edit_other_page", "edit_page", "set_page_script"}
		self.assertTrue(page_tools <= hidden)
		self.assertFalse({"run_python", "query_records", "remember"} & hidden)

	def test_a_turn_runs_at_a_plugin_home(self):
		session_id = AISession.create({"home": PLUGIN}).name
		workspace = Workspace(PLUGIN, context={"tab": "drafts"})
		runner = AgentRunner("hi", "m", "k", workspace=workspace, session_id=session_id)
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

		self.assertTrue(any('"tab": "drafts"' in str(m["content"]) for m in sent[0]))
		self.assertEqual(AISession.get(session_id).get_messages()[-1]["content"], "Hello.")
