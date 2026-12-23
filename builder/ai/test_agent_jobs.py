from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import api
from builder.ai.agent.loop import run_agent_job
from builder.ai.models import ModelRegistry
from builder.ai.session import page_home
from builder.ai.test_llm import OPENROUTER_MODEL as MODEL
from builder.ai.turns import TurnQueue

SECRET = "sk-or-secret"


def chat_session() -> tuple[str, str]:
	page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Bob job"}).insert().name
	session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": "Administrator"})
	return page, session.insert().name


class TestAgentJobs(IntegrationTestCase):
	def setUp(self):
		# these queue more turns than a site may have in flight, and no job ever ends them
		self.enterContext(patch.object(TurnQueue, "limit", return_value=1000))

	def test_queued_jobs_never_carry_the_api_key(self):
		page, session = chat_session()
		for queue in (
			lambda: api.run("hi", {"home": page_home(page)}, model=MODEL["name"]),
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
			api.run("hi", {"home": page_home(page)}, model=MODEL["name"], session_id=session, effort="xhigh")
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
			api.run("hi", {"home": page_home(page)}, model=MODEL["name"], session_id=session)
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
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.PageWorkspace"),
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			runner.return_value.turn_ticket = None
			run_agent_job("hi", MODEL["name"], screen_context={"home": "page:home"})

		self.assertEqual(runner.call_args.args, ("hi", MODEL["name"], SECRET))

	def test_the_job_builds_the_page_workspace_at_the_home(self):
		build = {"page_id": "new-page", "title": "Jobs"}
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.PageWorkspace") as build_workspace,
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			runner.return_value.turn_ticket = None
			run_agent_job(
				"hi",
				MODEL["name"],
				screen_context={"home": "page:home", "tab": 1},
				workspace_args={"page_id": "new-page", "next_builds": [build]},
			)

		screen = build_workspace.call_args.args[0]
		self.assertEqual((screen.home, screen.values), ("page:home", {"tab": 1}))
		self.assertEqual(build_workspace.call_args.kwargs, {"page_id": "new-page", "next_builds": [build]})
		runner.assert_called_once_with(
			"hi", MODEL["name"], SECRET, workspace=build_workspace.return_value, turn_ticket=None
		)

	def test_a_job_queued_before_workspace_args_builds_the_same_workspace(self):
		build = {"page_id": "new-page", "title": "Jobs"}
		with (
			patch("builder.ai.llm.resolve_api_key", return_value=SECRET),
			patch("builder.ai.agent.loop.PageWorkspace") as workspace_class,
			patch("builder.ai.agent.loop.AgentRunner") as runner,
		):
			runner.return_value.turn_ticket = None
			run_agent_job(
				"hi",
				MODEL["name"],
				home="page:home",
				context={"tab": 1},
				page_id="new-page",
				next_builds=[build],
				selected_block_ids=["b1"],
				canvas_theme="dark",
			)

		screen = workspace_class.call_args.args[0]
		self.assertEqual(screen.home, "page:home")
		self.assertEqual(screen.values, {"tab": 1, "selected_blocks": [{"id": "b1"}], "canvas_theme": "dark"})
		self.assertEqual(workspace_class.call_args.kwargs, {"page_id": "new-page", "next_builds": [build]})
		self.assertNotIn("context", runner.call_args.kwargs)
