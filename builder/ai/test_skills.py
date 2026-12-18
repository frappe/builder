import copy
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai import llm
from builder.ai.agent.context import CarriedSkillContext
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.context import PageContext
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import build_default_registry
from builder.ai.agent.tree import WorkingTree
from builder.ai.prompts import Prompts
from builder.ai.session import AISession, page_home
from builder.ai.skills import Skills
from builder.ai.test_page_changes import ScriptedModel, heading, make_page


def offered() -> dict[str, str]:
	"""Each tool a turn is offered, with its description."""
	return {
		schema["function"]["name"]: schema["function"]["description"]
		for schema in build_default_registry().schemas()
	}


def runner_on(root) -> AgentRunner:
	runner = AgentRunner("hi", model="m", api_key="k", workspace=PageWorkspace(page_home("page-x")))
	runner.workspace.tree = WorkingTree(root)
	return runner


class TestSkillBoundTools(UnitTestCase):
	def test_a_skill_bound_tool_is_offered_all_turn_and_names_its_skill(self):
		tools = offered()

		self.assertTrue(tools["connect_form"].startswith("Call only after read_skill('forms-and-data'). "))
		self.assertTrue(tools["edit_component"].startswith("Call only after read_skill('components'). "))
		self.assertNotIn("read_skill", tools["extract_component"])

	def test_calling_one_before_its_skill_asks_for_the_skill(self):
		runner = runner_on({"blockId": "root", "children": []})
		tool = runner.tools.get("write_page_data_script")

		out = runner.run_handler(tool, {"tool_name": tool.name, "args": {}})

		self.assertIn("read_skill('forms-and-data')", out)

	def test_a_page_with_a_component_brings_the_components_skill(self):
		instance = {
			"blockId": "nav123456",
			"element": "div",
			"extendedFromComponent": "c-missing",
			"children": [],
		}
		runner = runner_on({"blockId": "root", "element": "div", "children": [instance]})

		out = PageContext(runner.workspace).tree_text(runner)

		self.assertIn("components skill in full", out)
		self.assertIn("components", runner.attached_skills)


class TestTheTurnKeepsItsTools(IntegrationTestCase):
	def test_reading_a_skill_mid_turn_leaves_the_tools_as_they_were(self):
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		page = make_page("Home", f"sk-{frappe.generate_hash(length=6)}", [heading("skhead", "Hi")])
		session_id = AISession.create({"home": page_home(page)}).name
		write = ("write_page_data_script", {"script": "data.items = []"})
		model = ScriptedModel([("read_skill", {"name": "forms-and-data"}), write], "Done.")
		tools, sent = [], []

		def complete(model_id, messages, offered, *args, **kwargs):
			tools.append(copy.deepcopy(offered))
			sent.append(copy.deepcopy(messages))
			return model()

		runner = AgentRunner(
			"list them", "m", "k", workspace=PageWorkspace(page_home(page)), session_id=session_id
		)
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		self.assertEqual(tools[0], tools[1])
		# written in the round that read the skill, so before its guidance reached the model
		[refused] = [
			m["content"] for m in sent[1] if m.get("tool_call_id") == "call_write_page_data_script_1"
		]
		self.assertIn("read_skill('forms-and-data') before authoring", refused)


class TestSkillsAcrossTurns(IntegrationTestCase):
	def runner_after(self, message_type: str, skills: list[str], children=()) -> AgentRunner:
		runner = runner_on({"blockId": "root", "children": list(children)})
		session = AISession.create({"home": page_home(runner.page_id)}, "m")
		session.append_message(
			"assistant",
			"Which of the 412 do you still remember?",
			message_type=message_type,
			metadata={"status": "ui", "skills": skills},
		)
		runner.session_id = session.name
		return runner

	def test_an_answer_to_an_interview_card_gets_its_skill_back(self):
		runner = self.runner_after("clarification", ["new-page", "personal-site"])

		self.assertIn("personal-site skill in full", CarriedSkillContext().text(runner))

	def test_it_comes_back_with_new_page_on_a_page_with_content_too(self):
		heading = {"blockId": "h1", "element": "h1", "innerHTML": "Hi", "children": []}
		out = CarriedSkillContext().text(
			self.runner_after("clarification", ["new-page", "personal-site"], [heading])
		)

		self.assertIn("personal-site skill in full", out)
		self.assertIn("new-page skill in full", out)

	def test_only_a_card_carries_it(self):
		self.assertEqual(CarriedSkillContext().text(self.runner_after("chat", ["personal-site"])), "")
		self.assertEqual(CarriedSkillContext().text(self.runner_after("clarification", ["new-page"])), "")


class TestSkillIndex(IntegrationTestCase):
	def test_a_personal_site_is_routed_to_its_skill(self):
		self.assertIn("- personal-site: a person's own site", Skills.index())
		self.assertIn("read_skill('personal-site')", Prompts.AGENT_SYSTEM)
		self.assertTrue(Skills.read("personal-site").startswith("# Personal site"))
