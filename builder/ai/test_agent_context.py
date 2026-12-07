from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from builder.ai.agent.context import AgentContext, ContextProvider
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.session import page_home


def get_app_context(page_id):
	return f"Instructions for {page_id}"


def get_no_context(page_id):
	return None


def hooks(hook, *args, **kwargs):
	if hook == "builder_agent_context":
		return [f"{__name__}.get_app_context", f"{__name__}.get_no_context"]
	return []


class TestAgentContext(FrappeTestCase):
	def test_apps_add_instructions_for_the_open_page(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=PageWorkspace(page_home("page-x")))
		with patch("frappe.get_hooks", side_effect=hooks):
			self.assertEqual(AgentContext().text(runner), "Instructions for page-x")

	def test_a_dashboard_chat_asks_apps_with_no_page(self):
		runner = AgentRunner("hi", model="m", api_key="k")
		with patch("frappe.get_hooks", side_effect=hooks):
			self.assertEqual(AgentContext().text(runner), "Instructions for None")


class Fixed(ContextProvider):
	def __init__(self, value: str):
		self.value = value

	def text(self, turn) -> str:
		return self.value


class TestContextProviders(FrappeTestCase):
	def test_the_context_joins_each_providers_text_in_order(self):
		runner = AgentRunner("hi", model="m", api_key="k")
		runner.loop_model = "m"
		runner.context_providers = (Fixed("first"), Fixed(""), Fixed("second"))

		messages = runner.build_messages()

		self.assertIn({"role": "user", "content": "first\n\nsecond"}, messages)
