from types import SimpleNamespace
from unittest.mock import patch

from frappe.tests import UnitTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import build_default_registry
from builder.ai.agent.workspace import AgentWorkspace
from builder.ai.session import page_home


def turn(model="openrouter/test-model", page_id="page-x"):
	"""A turn on a page, or with no page, a dashboard turn."""
	workspace = PageWorkspace(page_home(page_id) if page_id else "dashboard")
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
		runner = AgentRunner("hi", model="m", api_key="k", workspace=PageWorkspace("dashboard"))
		runner.workspace.open(runner)

		self.assertFalse(runner.workspace.is_open)
		self.assertEqual(offered(turn(page_id=None)), offered(turn()))
		for name in ("edit_page", "generate_page", "set_page_script"):
			with self.subTest(name):
				out = runner.run_op({"tool_name": name, "args": {}})
				self.assertTrue(out.startswith("FAILED: this turn has no working page yet"), out)

	def test_a_turn_on_the_editors_page_changes_other_pages_with_edit_other_page(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=PageWorkspace(page_home("page-x")))

		out = runner.workspace.take(runner.tool_context, "page-y")

		self.assertIn("edit_other_page", out)
		self.assertEqual(runner.workspace.page_id, "page-x")

	def test_a_call_to_an_unavailable_tool_is_refused(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace("test"))
		runner.tool_context.unavailable_tools = frozenset({"research"})

		out = runner.run_op({"tool_name": "research", "args": {"question": "q"}})

		self.assertTrue(out.startswith("FAILED: research isn't available"), out)


class TestCachedToolOrder(UnitTestCase):
	def test_a_page_turn_offers_the_tools_in_the_order_the_cache_holds(self):
		# the schemas open the prompt the provider caches, so a new order misses it
		with patch("frappe.get_hooks", return_value=[]):
			names = build_default_registry().names()

		self.assertEqual(names, CACHED_ORDER)


CACHED_ORDER = [
	"generate_page",
	"edit_page",
	"edit_other_page",
	"create_page",
	"work_on_page",
	"read_page",
	"set_page_script",
	"attach_page_script",
	"update_script",
	"detach_page_script",
	"get_page_scripts",
	"present_ui",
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
		with (
			patch.object(registry.frappe, "get_hooks", return_value=["app.tools"]),
			patch.object(registry.frappe, "get_attr", return_value=lambda: [tool]),
			patch("builder.ai.agent.workspace.get_installed_workspaces", return_value=[]),
		):
			built = registry.build_default_registry()

		self.assertIs(built.get("app_tool"), tool)
