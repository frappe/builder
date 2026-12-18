from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.workspace import AgentWorkspace, get_installed_workspaces, get_workspace_class
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import ScriptedModel
from builder.builder.tests.plugin_fixtures import INSTALLATION_DOCTYPE, make_installation
from builder.plugins.app_plugins import get_plugin_app

PLUGIN = "acme/notes"


class NotesWorkspace(PageWorkspace):
	pass


class TestPluginWorkspace(IntegrationTestCase):
	def setUp(self):
		make_installation(PLUGIN)

	def runner(self, workspace) -> AgentRunner:
		return AgentRunner("hi", model="m", api_key="k", workspace=workspace)

	def test_a_plugin_home_is_named_by_the_plugin(self):
		for home in (PLUGIN, f"{PLUGIN}:drafts"):
			with self.subTest(home=home):
				workspace = get_workspace_class(home)(home)
				self.assertIs(type(workspace), PageWorkspace)
				self.assertEqual((workspace.home, workspace.page_id), (home, None))

	def test_the_app_that_ships_a_plugin_gives_its_homes_a_workspace(self):
		frappe.db.set_value(INSTALLATION_DOCTYPE, {"plugin": PLUGIN}, "source_app", "acme_app")
		with self.workspace_hook(f"{__name__}.NotesWorkspace"):
			self.assertIs(get_workspace_class(PLUGIN), NotesWorkspace)
		# the base class has no working page for Builder's page tools, and a Card is no workspace
		for path in ("builder.ai.agent.workspace.AgentWorkspace", "builder.ai.agent.workspace.Card"):
			with (
				self.subTest(path=path),
				self.workspace_hook(path),
				self.assertRaises(frappe.ValidationError),
			):
				get_workspace_class(PLUGIN)

	def test_a_plugin_in_development_is_found_in_the_apps_manifests(self):
		with (
			patch(
				"builder.plugins.app_plugins.frappe.get_installed_apps", return_value=["frappe", "acme_app"]
			),
			patch(
				"builder.plugins.app_plugins.find_app_plugin",
				side_effect=lambda app, plugin: app == "acme_app",
			),
		):
			self.assertEqual(get_plugin_app(PLUGIN), "acme_app")

	def test_installed_workspaces_come_in_the_order_of_the_installed_apps(self):
		paths = {
			"b_app": ["builder.ai.agent.page.workspace.PageWorkspace"],
			"a_app": ["builder.ai.agent.workspace.AgentWorkspace"],
		}
		with (
			patch(
				"builder.ai.agent.workspace.frappe.get_installed_apps",
				return_value=["b_app", "builder", "a_app"],
			),
			patch(
				"builder.ai.agent.workspace.frappe.get_hooks",
				side_effect=lambda hook, app_name: paths.get(app_name, []),
			),
		):
			self.assertEqual(get_installed_workspaces(), [PageWorkspace, AgentWorkspace])

	def workspace_hook(self, path: str):
		get_hooks = frappe.get_hooks

		def hooks(hook=None, *args, app_name=None, **kwargs):
			if hook == "builder_agent_workspace" and app_name == "acme_app":
				return [path]
			return get_hooks(hook, *args, app_name=app_name, **kwargs)

		return patch("frappe.get_hooks", side_effect=hooks)

	def test_in_developer_mode_a_disabled_plugin_has_homes_for_its_dev_server(self):
		make_installation("acme/off", enabled=0)
		with patch.dict(frappe.conf, {"developer_mode": 1}):
			self.assertIs(get_workspace_class("acme/off"), PageWorkspace)
			with self.assertRaises(frappe.ValidationError):
				get_workspace_class("notes:1")

	def test_the_page_workspace_takes_the_editors_screen_keys(self):
		screen = {"selected_blocks": [{"id": "hero", "label": "Hero"}], "canvas_theme": "dark"}
		workspace = PageWorkspace(PLUGIN, screen_context=screen)

		self.assertEqual(PageWorkspace.screen_keys, tuple(screen))
		self.assertEqual(
			(workspace.selected_blocks, workspace.canvas_theme), (screen["selected_blocks"], "dark")
		)

	def test_every_home_gets_the_same_system_prompt_and_tools_in_the_same_order(self):
		# the provider caches the prompt from its start, so a chat that moves home keeps its cache
		homes = (PageWorkspace(page_home("missing-page")), PageWorkspace("dashboard"), NotesWorkspace(PLUGIN))
		runners = [self.runner(workspace) for workspace in homes]

		schemas = [runner.tools.schemas(runner.tools.unavailable(runner.tool_context)) for runner in runners]

		self.assertEqual({runner.system_prompt for runner in runners}, {runners[0].system_prompt})
		self.assertEqual(schemas[1:], schemas[:1] * 2)
		self.assertTrue({"edit_page", "query_records", "work_on_page"} <= set(runners[0].tools.names()))

	def test_a_turn_runs_at_a_plugin_home(self):
		session_id = AISession.create({"home": PLUGIN}).name
		workspace = get_workspace_class(PLUGIN)(PLUGIN)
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

		self.assertTrue(any("No page is open" in str(message["content"]) for message in sent[0]))
		self.assertEqual(AISession.get(session_id).get_messages()[-1]["content"], "Hello.")
