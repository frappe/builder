from unittest.mock import patch

from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai.agent.context import CarriedSkillContext
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.context import PageContext
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import build_default_registry
from builder.ai.agent.tools.skills import run_read_skill
from builder.ai.agent.tree import WorkingTree
from builder.ai.prompts import Prompts
from builder.ai.session import AISession, page_home
from builder.ai.skills import Skills


def offered(skills=None) -> set[str]:
	return {schema["function"]["name"] for schema in build_default_registry().schemas(skills)}


def runner_on(root) -> AgentRunner:
	runner = AgentRunner("hi", model="m", api_key="k", workspace=PageWorkspace(page_home("page-x")))
	runner.workspace.tree = WorkingTree(root)
	return runner


class TestSkillBoundTools(UnitTestCase):
	def test_a_skill_bound_tool_is_offered_only_with_its_skill(self):
		self.assertNotIn("connect_form", offered())
		self.assertIn("connect_form", offered({"forms-and-data"}))
		self.assertNotIn("edit_component", offered({"forms-and-data"}))
		self.assertIn("extract_component", offered())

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


class TestSkillLinesForTheTurnsTools(UnitTestCase):
	def test_a_turn_with_connect_form_reads_how_to_call_it(self):
		guide = Skills.read("forms-and-data")

		self.assertIn("Call connect_form(", guide)
		self.assertNotIn("mailto:", guide)
		self.assertNotIn("{{with", guide)  # nor {{without

	def test_a_user_who_cant_create_doctypes_reads_what_to_say_instead(self):
		# a Website Manager, say: Web Form create, but no DocType create
		runner = runner_on({"blockId": "root", "children": []})
		with patch("frappe.has_permission", return_value=False):
			runner.tool_context.unavailable_tools = runner.tools.unavailable(runner.tool_context)

		guide = run_read_skill(runner.tool_context, {"name": "forms-and-data"})

		self.assertNotIn("Call connect_form(", guide)
		self.assertIn("someone who can create DocTypes on this site", guide)
		self.assertIn("mailto:", guide)
		self.assertNotIn("{{with", guide)  # nor {{without

	def test_a_host_that_withheld_connect_form_gets_the_same_true_line(self):
		# frappe.page's own site keeps Bob to page tools, whoever is signed in
		runner = runner_on({"blockId": "root", "children": []})
		runner.tools.keep_only(set(runner.tools.names()) - {"connect_form"})

		guide = run_read_skill(runner.tool_context, {"name": "forms-and-data"})

		self.assertNotIn("Call connect_form(", guide)
		self.assertIn("you have no connect_form", guide)
		self.assertNotIn("account can't", guide)
