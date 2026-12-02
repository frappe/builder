from types import SimpleNamespace
from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.registry import build_default_registry


def turn(model="openrouter/test-model", page_id="page-x"):
	return SimpleNamespace(
		loop_model=model, model=model, api_key="key", page_id=page_id, open_page_id=page_id
	)


def offered(ctx, skills=("forms-and-data",)):
	registry = build_default_registry()
	return {s["function"]["name"] for s in registry.schemas(set(skills), registry.unavailable(ctx))}


class TestToolAvailability(FrappeTestCase):
	def test_research_needs_an_openrouter_model(self):
		self.assertIn("research", offered(turn()))
		self.assertNotIn("research", offered(turn("codex/gpt-x")))

	def test_doctype_tools_need_doctype_create(self):
		with patch("frappe.has_permission", return_value=False):
			tools = offered(turn())

		self.assertNotIn("create_doctype", tools)
		self.assertNotIn("connect_form", tools)
		self.assertIn("write_page_data_script", tools)

	def test_a_chat_with_no_page_gets_no_canvas_tools(self):
		tools = offered(turn(page_id=None))

		self.assertIn("generate_page", offered(turn()))
		self.assertNotIn("generate_page", tools)
		self.assertIn("create_page", tools)
		# it changes another page, named in `page`, on the server
		self.assertIn("edit_page", tools)

	def test_only_a_dashboard_chat_takes_a_working_page(self):
		self.assertIn("work_on_page", offered(turn(page_id=None)))
		self.assertNotIn("work_on_page", offered(turn()))

	def test_a_page_tool_without_a_page_is_refused(self):
		runner = AgentRunner("hi", model="m", api_key="k")

		out = runner.run_op({"tool_name": "edit_page", "args": {"ops": '@x "y"'}}, {})

		self.assertIn("work_on_page", out)

	def test_a_call_to_an_unavailable_tool_is_refused(self):
		runner = AgentRunner("hi", model="m", api_key="k")
		runner.unavailable_tools = frozenset({"research"})

		out = runner.run_op({"tool_name": "research", "args": {"question": "q"}}, {})

		self.assertTrue(out.startswith("FAILED: research isn't available"), out)


class TestAppTools(FrappeTestCase):
	"""An app gives Bob its own tools through the builder_agent_tools hook."""

	def test_an_app_gives_bob_tools_through_the_hook(self):
		from builder.ai.agent import registry

		tool = registry.Tool(name="app_tool", side="server", description="d", parameters={}, handler=print)
		with (
			patch.object(registry.frappe, "get_hooks", return_value=["app.tools"]),
			patch.object(registry.frappe, "get_attr", return_value=lambda: [tool]),
		):
			built = registry.build_default_registry()

		self.assertIs(built.get("app_tool"), tool)
