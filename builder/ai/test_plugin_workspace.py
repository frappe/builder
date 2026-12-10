from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.context import ScreenContext
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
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
				workspace = get_workspace_class(home)(home, screen_context={"tab": "drafts"})
				self.assertIs(type(workspace), PageWorkspace)
				self.assertEqual((workspace.home, workspace.page_id), (home, None))
				self.assertEqual(workspace.screen_context, {"tab": "drafts"})

	def test_an_app_gives_its_plugin_a_workspace_of_its_own(self):
		with self.workspace_hook("builder.ai.agent.workspace.Workspace"):
			self.assertIs(get_workspace_class(PLUGIN), Workspace)
		with (
			self.workspace_hook("builder.ai.agent.workspace.Card"),
			self.assertRaises(frappe.ValidationError),
		):
			get_workspace_class(PLUGIN)

	def workspace_hook(self, path: str):
		get_hooks = frappe.get_hooks

		def hooks(hook=None, *args, **kwargs):
			return (
				{PLUGIN: [path]} if hook == "builder_agent_workspaces" else get_hooks(hook, *args, **kwargs)
			)

		return patch("frappe.get_hooks", side_effect=hooks)

	def test_the_editors_screen_is_told_by_the_page_context_alone(self):
		screen = {
			"selected_blocks": [{"id": "hero", "label": "Hero"}],
			"canvas_theme": "dark",
			"tab": "drafts",
		}
		workspace = PageWorkspace(PLUGIN, screen_context=screen)
		turn = self.runner(workspace)

		told = next(p for p in workspace.context_providers if isinstance(p, ScreenContext)).text(turn)
		self.assertNotIn("canvas_theme", told)
		self.assertNotIn("selected_blocks", told)
		self.assertIn('"tab": "drafts"', told)
		self.assertEqual((workspace.selected_block_ids, workspace.canvas_theme), (["hero"], "dark"))

	def test_a_workspace_with_no_pages_has_no_page_tools(self):
		names = set(Workspace(PLUGIN).registry.names())

		self.assertIn("query_records", names)
		self.assertFalse({"edit_page", "read_page", "create_page", "set_home_page"} & names)

	def test_a_workspace_with_no_pages_gets_no_page_rules(self):
		self.assertNotIn("edit_page", self.runner(Workspace(PLUGIN)).system_prompt)
		self.assertIn("edit_page", self.runner(PageWorkspace(PLUGIN)).system_prompt)

	def test_a_turn_runs_at_a_plugin_home(self):
		session_id = AISession.create({"home": PLUGIN}).name
		workspace = get_workspace_class(PLUGIN)(PLUGIN, screen_context={"tab": "drafts"})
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
