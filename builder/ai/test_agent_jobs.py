from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import api
from builder.ai.agent.loop import run_agent_job
from builder.ai.models import ModelRegistry
from builder.ai.session import page_home
from builder.ai.test_llm import OPENROUTER_MODEL as MODEL

SECRET = "sk-or-secret"


def chat_session() -> tuple[str, str]:
	page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Bob job"}).insert().name
	session = frappe.get_doc(
		{"doctype": "Builder AI Session", "session_user": "Administrator", "home": page_home(page)}
	)
	return page, session.insert().name


class TestAgentJobs(IntegrationTestCase):
	def test_queued_jobs_never_carry_the_api_key(self):
		page, session = chat_session()
		for queue in (
			lambda: api.run("hi", page_home(page), model=MODEL["name"]),
			lambda: api.resume_after_action(session, "Applied."),
		):
			with (
				patch.object(ModelRegistry, "find", return_value=MODEL),
				patch("builder.ai.api.resolve_api_key", return_value=SECRET),
				patch("frappe.enqueue") as enqueue,
			):
				queue()

			self.assertNotIn("api_key", enqueue.call_args.kwargs)
			self.assertNotIn(SECRET, enqueue.call_args.kwargs.values())

	def test_a_resumed_turn_keeps_the_picked_effort(self):
		page, session = chat_session()
		with (
			patch.object(ModelRegistry, "find", return_value=MODEL),
			patch("builder.ai.api.resolve_api_key", return_value=SECRET),
			patch("frappe.enqueue") as enqueue,
		):
			api.run("hi", page_home(page), model=MODEL["name"], session_id=session, effort="xhigh")
			api.resume_after_action(session, "Applied.")

		self.assertEqual(
			[(c.kwargs["effort"], c.kwargs["timeout"]) for c in enqueue.call_args_list], [("xhigh", 3600)] * 2
		)

	def test_a_sent_message_reports_ai_usage_and_a_resumed_turn_does_not(self):
		page, session = chat_session()
		with (
			patch.object(ModelRegistry, "find", return_value=MODEL),
			patch("builder.ai.api.resolve_api_key", return_value=SECRET),
			patch("frappe.enqueue"),
			patch("builder.ai.api.capture") as capture,
		):
			api.run("hi", page_home(page), model=MODEL["name"], session_id=session)
			api.resume_after_action(session, "Applied.")

		capture.assert_called_once_with("builder_ai_used", "builder")

	def test_a_resume_without_a_key_queues_nothing(self):
		_, session = chat_session()

		with (
			patch("builder.ai.api.resolve_api_key", side_effect=frappe.ValidationError),
			patch("frappe.enqueue") as enqueue,
		):
			self.assertFalse(api.resume_after_action(session, "Applied."))
		enqueue.assert_not_called()

	def test_the_job_resolves_its_own_key(self):
		for queued in ({}, {"api_key": "sk-stale"}):
			with (
				self.subTest(queued=queued),
				patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
				patch("builder.ai.agent.loop.get_workspace_class"),
				patch("builder.ai.agent.loop.AgentRunner") as runner,
			):
				run_agent_job("hi", MODEL["name"], home="page:home", **queued)

				self.assertEqual(runner.call_args.args, ("hi", MODEL["name"], SECRET))

	def test_the_job_builds_the_workspace_of_the_home(self):
		build = {"page_id": "new-page", "title": "Jobs"}
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.get_workspace_class") as workspace_class,
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			run_agent_job(
				"hi",
				MODEL["name"],
				home="page:home",
				context={"tab": 1},
				workspace_args={"page_id": "new-page", "next_builds": [build]},
			)

		workspace_class.assert_called_once_with("page:home")
		build_workspace = workspace_class.return_value
		build_workspace.assert_called_once_with(
			"page:home", context={"tab": 1}, page_id="new-page", next_builds=[build]
		)
		runner.assert_called_once_with("hi", MODEL["name"], SECRET, workspace=build_workspace.return_value)

	def test_a_job_queued_before_workspace_args_still_builds_its_page(self):
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.get_workspace_class") as workspace_class,
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			run_agent_job("hi", MODEL["name"], home="dashboard", page_id="new-page", next_builds=[])

		workspace_class.return_value.assert_called_once_with("dashboard", context=None, page_id="new-page")
		self.assertNotIn("page_id", runner.call_args.kwargs)

	def test_a_job_queued_before_homes_gets_the_home_of_its_open_page(self):
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.get_workspace_class") as workspace_class,
			patch("builder.ai.agent.loop.AgentRunner"),
		):
			run_agent_job("hi", MODEL["name"], page_id="new-page", open_page_id="home")

		workspace_class.return_value.assert_called_once_with("page:home", context=None, page_id="new-page")

	def test_a_job_queued_before_the_screen_went_in_context_keeps_it(self):
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.get_workspace_class") as workspace_class,
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			run_agent_job(
				"hi", MODEL["name"], home="page:home", canvas_theme="dark", selected_block_ids=["a"]
			)

		workspace_class.return_value.assert_called_once_with(
			"page:home", context={"canvas_theme": "dark", "selected_block_ids": ["a"]}
		)
		self.assertNotIn("canvas_theme", runner.call_args.kwargs)
