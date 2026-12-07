from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import api
from builder.ai.agent.loop import run_agent_job
from builder.ai.models import ModelRegistry
from builder.ai.test_llm import OPENROUTER_MODEL as MODEL

SECRET = "sk-or-secret"


def chat_session() -> tuple[str, str]:
	page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Bob job"}).insert().name
	session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": "Administrator", "page": page})
	return page, session.insert().name


class TestAgentJobs(FrappeTestCase):
	def test_queued_jobs_never_carry_the_api_key(self):
		page, session = chat_session()
		for queue in (
			lambda: api.run("hi", page, model=MODEL["name"]),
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
			api.run("hi", page, model=MODEL["name"], session_id=session, effort="xhigh")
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
			api.run("hi", page, model=MODEL["name"], session_id=session)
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
				patch("builder.ai.agent.loop.AgentRunner") as runner,
			):
				run_agent_job("hi", MODEL["name"], **queued)

				runner.assert_called_once_with("hi", MODEL["name"], SECRET, workspace=None)

	def test_the_job_builds_the_page_workspace(self):
		build = {"page_id": "new-page", "title": "Jobs"}
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.PageWorkspace") as workspace,
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			run_agent_job("hi", MODEL["name"], page_id="new-page", open_page_id="home", next_builds=[build])

		workspace.assert_called_once_with("new-page", "home", [build], False)
		runner.assert_called_once_with("hi", MODEL["name"], SECRET, workspace=workspace.return_value)

	def test_a_dashboard_job_gets_a_workspace_with_no_page(self):
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			run_agent_job("hi", MODEL["name"], in_dashboard=True)

		workspace = runner.call_args.kwargs["workspace"]
		self.assertEqual((workspace.page_id, workspace.channel), (None, "dashboard"))
