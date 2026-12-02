from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import api
from builder.ai.agent.loop import AgentRunner, run_agent_job
from builder.ai.models import ModelRegistry
from builder.ai.session import AISession
from builder.ai.test_llm import OPENROUTER_MODEL as MODEL
from builder.ai.turns import TurnQueue

SECRET = "sk-or-secret"


def chat_session() -> tuple[str, str]:
	page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Bob job"}).insert().name
	session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": "Administrator", "page": page})
	return page, session.insert().name


class TestAgentJobs(FrappeTestCase):
	def setUp(self):
		# these queue more turns than a site may have in flight, and no job ever ends them
		self.enterContext(patch.object(TurnQueue, "limit", return_value=1000))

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

	def test_a_resumed_turn_reads_the_outcome_from_history_not_its_prompt(self):
		_, session = chat_session()
		chat = AISession(frappe.get_doc(AISession.DOCTYPE, session))
		chat.append_message("user", "set the brand colour")
		chat.append_message("assistant", "Change it?", metadata={"status": "action_applied"})
		chat.append_message("assistant", "Brand colour set to teal.", message_type="status")
		with (
			patch.object(ModelRegistry, "find", return_value=MODEL),
			patch("builder.ai.api.resolve_api_key", return_value=SECRET),
			patch("frappe.enqueue") as enqueue,
		):
			api.resume_after_action(session, "Brand colour set to teal.")

		prompt = enqueue.call_args.kwargs["prompt"]
		self.assertNotIn("teal", prompt)
		history = chat.build_context_messages(prompt=prompt)
		self.assertEqual(history[-1], {"role": "assistant", "content": "Brand colour set to teal."})

	def test_the_runner_replays_a_resumed_turns_outcome(self):
		page, session = chat_session()
		chat = AISession(frappe.get_doc(AISession.DOCTYPE, session))
		chat.append_message("user", "set the brand colour")
		chat.append_message("assistant", "Brand colour set to teal.", message_type="status")
		runner = AgentRunner("The card above was answered.", "m", "k", page_id=page, session_id=session)

		messages = runner.build_messages()
		self.assertEqual(
			messages[runner.history_end_index], {"role": "assistant", "content": "Brand colour set to teal."}
		)

	def test_the_runner_shows_a_sent_prompt_once(self):
		page, session = chat_session()
		chat = AISession(frappe.get_doc(AISession.DOCTYPE, session))
		chat.append_message("user", "make it blue")
		chat.append_message("assistant", "Made it blue.")
		chat.append_message("user", "now red")
		runner = AgentRunner("now red", "m", "k", page_id=page, session_id=session)

		messages = runner.build_messages()
		self.assertEqual(
			messages[runner.history_end_index], {"role": "assistant", "content": "Made it blue."}
		)
		self.assertEqual(sum("now red" in str(m["content"]) for m in messages), 1)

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
				runner.return_value.turn_ticket = None
				run_agent_job("hi", MODEL["name"], page_id="some-page", **queued)

				runner.assert_called_once_with(
					"hi", MODEL["name"], SECRET, turn_ticket=None, page_id="some-page"
				)
