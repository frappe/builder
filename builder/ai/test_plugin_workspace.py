from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.workspace import get_workspace_class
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
				self.assertIs(type(workspace), PageWorkspace)
				self.assertEqual((workspace.channel, workspace.page_id), (home, None))
				self.assertEqual(workspace.context, {"tab": "drafts"})

	def test_a_plugin_home_takes_a_page_as_the_dashboard_does(self):
		runner = self.runner(PageWorkspace(PLUGIN))
		hidden = runner.registry.unavailable(runner)

		self.assertIn("edit_page", hidden)
		self.assertFalse({"work_on_page", "read_page", "create_page", "edit_other_page"} & hidden)

	def test_a_turn_runs_at_a_plugin_home(self):
		session_id = AISession.create({"home": PLUGIN}).name
		workspace = get_workspace_class(PLUGIN)(PLUGIN, context={"tab": "drafts"})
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

		context = next(m["content"] for m in sent[0] if '"tab": "drafts"' in str(m["content"]))
		self.assertIn("No page is open", context)
		self.assertEqual(AISession.get(session_id).get_messages()[-1]["content"], "Hello.")
