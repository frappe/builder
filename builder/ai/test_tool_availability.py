from types import SimpleNamespace
from unittest.mock import patch

from frappe.tests import UnitTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import Tool, build_default_registry
from builder.ai.agent.workspace import AgentWorkspace
from builder.ai.screen import ScreenContext
from builder.ai.session import page_home


def turn(model="openrouter/test-model", page_id="page-x"):
	"""A turn on a page, or with no page, a dashboard turn."""
	workspace = PageWorkspace(ScreenContext(page_home(page_id) if page_id else "dashboard"))
	return SimpleNamespace(loop_model=model, model=model, api_key="key", workspace=workspace)


def offered(ctx):
	registry = build_default_registry()
	return {s["function"]["name"] for s in registry.schemas(registry.unavailable(ctx))}


class TestToolAvailability(UnitTestCase):
	def test_research_needs_an_openrouter_model(self):
		self.assertIn("research", offered(turn()))
		self.assertNotIn("research", offered(turn("codex/gpt-x")))

	def test_doctype_tools_need_doctype_create(self):
		with patch("frappe.has_permission", return_value=False):
			tools = offered(turn())

		self.assertNotIn("create_doctype", tools)
		self.assertNotIn("connect_form", tools)
		self.assertIn("write_page_data_script", tools)

	def test_a_chat_with_no_page_refuses_the_page_tools_but_keeps_their_schemas(self):
		runner = AgentRunner(
			"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext("dashboard"))
		)
		runner.workspace.open(runner)

		self.assertFalse(runner.workspace.is_open)
		self.assertEqual(offered(turn(page_id=None)), offered(turn()))
		for name in ("edit_page", "generate_page", "set_page_script"):
			with self.subTest(name):
				out = runner.run_op({"tool_name": name, "args": {}})
				self.assertTrue(out.startswith("FAILED: this turn has no working page yet"), out)

	def test_open_workspace_refuses_a_workspace_no_app_gives(self):
		runner = AgentRunner(
			"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext("dashboard"))
		)

		out = runner.open_workspace("nope", None)

		self.assertTrue(out.startswith("FAILED: there is no workspace named 'nope'"), out)

	def test_an_app_tool_waits_until_the_turn_opens_its_workspace(self):
		runner = AgentRunner(
			"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext("dashboard"))
		)
		runner.tools.extend([PIN_NOTE])
		op = {"tool_name": "pin_note", "args": {}}

		with patch(
			"builder.ai.agent.workspace.get_app_workspaces", return_value=[("notes_app", NotesWorkspace)]
		):
			refused = runner.run_op(op)
			opened = runner.open_workspace("notes_app/notes", "n1")
		ran = runner.run_op(op)
		runner.close_workspaces()

		self.assertEqual(
			refused, "FAILED: open its workspace first, with open_workspace('notes_app/notes', <target>)."
		)
		self.assertEqual(opened, "The notes_app/notes workspace is open. Its tools work now.")
		self.assertEqual(ran, "pinned")
		self.assertFalse(runner.workspaces[-1].is_open)

	def test_a_call_to_an_unavailable_tool_is_refused(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		runner.tool_context.unavailable_tools = frozenset({"research"})

		out = runner.run_op({"tool_name": "research", "args": {"question": "q"}})

		self.assertTrue(out.startswith("FAILED: research isn't available"), out)


class NotesWorkspace(AgentWorkspace):
	name = "notes"


PIN_NOTE = Tool(
	name="pin_note",
	side="server",
	description="Pin the open note.",
	parameters={"type": "object", "properties": {}},
	handler=lambda ctx, args: "pinned",
	require_workspace=NotesWorkspace,
)


class TestCachedToolOrder(UnitTestCase):
	def test_a_page_turn_offers_the_tools_in_the_order_the_cache_holds(self):
		# the schemas open the prompt the provider caches, so a new order misses it
		with patch("frappe.get_hooks", return_value=[]):
			names = build_default_registry().names()

		self.assertEqual(names, CACHED_ORDER)


CACHED_ORDER = [
	"generate_page",
	"edit_page",
	"create_page",
	"open_workspace",
	"read_page",
	"set_page_script",
	"attach_page_script",
	"update_script",
	"detach_page_script",
	"get_page_scripts",
	"present_ui",
	"show_screen",
	"remember",
	"list_doctypes",
	"get_doctype_schema",
	"query_records",
	"get_document",
	"write_page_data_script",
	"create_doctype",
	"seed_sample_data",
	"run_python",
	"connect_form",
	"set_page_settings",
	"set_design_token",
	"set_home_page",
	"publish_page",
	"edit_global_settings",
	"search_images",
	"search_videos",
	"read_url",
	"research",
	"preview_page",
	"extract_component",
	"edit_component",
	"read_skill",
	"write_plugin",
	"read_plugin",
	"read_editor_source",
]


class TestAppTools(UnitTestCase):
	"""An app gives Bob its own tools through its workspace, or the deprecated builder_agent_tools hook."""

	def test_an_installed_workspace_gives_bob_its_tools(self):
		from builder.ai.agent import registry
		from builder.ai.agent.workspace import AgentWorkspace

		tool = registry.Tool(name="app_tool", side="server", description="d", parameters={}, handler=print)

		class AppWorkspace(AgentWorkspace):
			get_tools = staticmethod(lambda: [tool])

		with patch("builder.ai.agent.workspace.get_installed_workspaces", return_value=[AppWorkspace]):
			built = registry.build_default_registry()

		self.assertIs(built.get("app_tool"), tool)
		self.assertEqual(built.names()[-1], "app_tool")

	def test_an_app_gives_bob_tools_through_the_hook(self):
		from builder.ai.agent import registry

		tool = registry.Tool(name="app_tool", side="server", description="d", parameters={}, handler=print)
		app_tools = {"builder_agent_tools": ["app.tools"]}
		with (
			patch.object(registry.frappe, "get_hooks", side_effect=lambda hook: app_tools.get(hook, [])),
			patch.object(registry.frappe, "get_attr", return_value=lambda: [tool]),
			patch("builder.ai.agent.workspace.get_installed_workspaces", return_value=[]),
		):
			built = registry.build_default_registry()

		self.assertIs(built.get("app_tool"), tool)
