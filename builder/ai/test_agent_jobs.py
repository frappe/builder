from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import api, llm
from builder.ai.agent.loop import AgentRunner, run_agent_job
from builder.ai.agent.tree import WorkingTree
from builder.ai.models import ModelRegistry
from builder.ai.session import AISession
from builder.ai.test_llm import OPENROUTER_MODEL as MODEL
from builder.ai.test_page_changes import ScriptedModel
from builder.ai.turns import TurnQueue
from builder.builder.tests.hosting_hooks import hosting_hooks, no_say

SECRET = "sk-or-secret"


def keep(case, context):
	"""Keep `context` (a patcher or any context manager) on for the rest of the test: unittest's
	enterContext needs Python 3.11."""
	entered = context.__enter__()
	case.addCleanup(context.__exit__, None, None, None)
	return entered


def chat_session() -> tuple[str, str]:
	page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Bob job"}).insert().name
	session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": "Administrator", "page": page})
	return page, session.insert().name


class TestAgentJobs(FrappeTestCase):
	def setUp(self):
		# these queue more turns than a site may have in flight, and no job ever ends them
		keep(self, patch.object(TurnQueue, "limit", return_value=1000))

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

	def resume(self, card: dict | None = None) -> dict:
		_, session = chat_session()
		with (
			patch.object(ModelRegistry, "find", return_value=MODEL),
			patch("builder.ai.api.resolve_api_key", return_value=SECRET),
			patch("frappe.enqueue") as enqueue,
			# every tool, whatever a hosting app on this site withholds
			hosting_hooks(builder_allowed_agent_tools=[no_say]),
		):
			self.assertTrue(api.resume_after_action(session, "Applied.", card))
		return enqueue.call_args.kwargs

	def test_a_resume_with_no_card_queues_the_job_it_always_did(self):
		job = self.resume()

		for added in ("skills", "inherit_revert", "next_builds"):
			self.assertNotIn(added, job)
		self.assertEqual(job["page_id"], job["open_page_id"])
		self.assertEqual(
			job["prompt"],
			"The card above was answered. Continue with what you were doing. Do not repeat this step.",
		)

	def test_a_resume_after_a_skill_bound_tool_carries_its_skill(self):
		self.assertEqual(
			self.resume({"kind": "create_doctype", "sameStep": []})["skills"], ["forms-and-data"]
		)
		self.assertNotIn("skills", self.resume({"kind": "set_home_page", "sameStep": []}))
		# a card saved before cards kept sameStep
		self.assertNotIn("skills", self.resume({"kind": "create_doctype"}))

	def test_a_skipped_card_carries_no_skill_on(self):
		_, session = chat_session()
		card = AISession.get(session).append_message(
			"assistant",
			"Create the Event DocType?",
			message_type="clarification",
			metadata={"status": "pending_action", "kind": "create_doctype", "payload": {}, "sameStep": []},
		)

		with (
			patch.object(api, "continue_session", return_value=True) as resume,
			hosting_hooks(builder_allowed_agent_tools=[no_say]),
		):
			api.confirm_pending_settings(card, "skip")

		# the outcome reaches the next turn as the status row history replays, not in its prompt
		self.assertEqual(
			AISession.get(session).get_messages()[-1]["content"], "Skipped. Nothing was changed."
		)
		self.assertTrue(resume.call_args.args[1].startswith("The card above was answered."))
		self.assertNotIn("Skipped", resume.call_args.args[1])
		self.assertNotIn("skills", resume.call_args.kwargs)

	def test_a_carried_skill_offers_its_tools_from_the_first_round(self):
		page, session = chat_session()
		model = ScriptedModel("Done.")
		offered = []

		def first_round(*args, **kwargs):
			offered.extend(tool["function"]["name"] for tool in args[2])
			return model()

		with (
			hosting_hooks(builder_allowed_agent_tools=[no_say]),
			patch.object(llm, "complete_with_tools", first_round),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
			patch.object(AgentRunner, "checkpoint"),
		):
			runner = AgentRunner("x", "m", "k", page_id=page, session_id=session, skills=["forms-and-data"])
			runner.run()

		self.assertIn("forms-and-data", runner.attached_skills)
		self.assertIn("seed_sample_data", offered)


class AbortedTransaction:
	"""A Postgres transaction an error aborted: every write fails until a rollback. Frappe's
	log_error raises then, or on newer versions logs and returns nothing (`raises`)."""

	def __init__(self, raises: bool):
		self.aborted = False
		self.raises = raises

	def rollback(self, *args, **kwargs):
		self.aborted = False

	def log_error(self, *args, **kwargs):
		if not self.aborted:
			return SimpleNamespace(name="error-log")
		if self.raises:
			raise Exception("InFailedSqlTransaction: current transaction is aborted")


class TestTurnEnds(FrappeTestCase):
	"""Every turn the server starts ends with an event the chat can see."""

	def setUp(self):
		_, self.session_id = chat_session()
		self.events = []
		keep(self, patch("frappe.publish_realtime", self.record))

	def record(self, event, message=None, after_commit=False, **kwargs):
		if event.startswith("ai_chat_"):
			kind = event.removeprefix("ai_chat_").removesuffix(f"_{self.session_id}")
			self.events.append((kind, message, after_commit))

	def runner(self) -> AgentRunner:
		return AgentRunner("hi", "m", "k", session_id=self.session_id)

	def statuses(self) -> list[str]:
		return [m["metadata"].get("status") for m in AISession.get(self.session_id).get_messages()]

	def test_a_turn_failing_in_an_aborted_transaction_still_reports_its_error(self):
		for raises in (True, False):
			db = AbortedTransaction(raises)
			self.events = []

			def fail(messages):
				db.aborted = True
				raise frappe.QueryDeadlockError

			runner = self.runner()
			with (
				self.subTest(raises=raises),
				patch.object(runner, "call_tool_llm", fail),
				patch.object(frappe.db, "rollback", db.rollback),
				patch("frappe.log_error", db.log_error),
			):
				runner.run_turn(0)

				self.assertFalse(db.aborted)
				self.assertEqual([e[0] for e in self.events if e[0] in ("complete", "error")], ["error"])
				self.assertEqual(self.statuses()[-1], "error")

	def test_a_failure_that_leaves_the_transaction_usable_keeps_the_rounds_work(self):
		from builder.ai.agent.loop import NotesSentNow

		AISession.queue_note(self.session_id, "make it blue")
		self.addCleanup(AISession.clear_notes, self.session_id)
		failures = iter([NotesSentNow(), Exception("529 overloaded")])

		def call(messages):
			raise next(failures)

		runner = self.runner()
		rollback = MagicMock()
		with patch.object(runner, "call_tool_llm", call), patch.object(frappe.db, "rollback", rollback):
			runner.run_turn(0)

		rollback.assert_not_called()
		# the note the turn read before the provider failed stays in the chat
		messages = AISession.get(self.session_id).get_messages()
		self.assertEqual([m["content"] for m in messages][:1], ["make it blue"])
		self.assertEqual(self.events[-1][0], "error")

	def test_a_final_commit_that_raises_sends_the_error_at_once_and_is_not_retried(self):
		runner = self.runner()
		commit = MagicMock(side_effect=[frappe.QueryDeadlockError, None])
		with (
			patch.object(runner, "run_turn", lambda started: runner.emit("complete", after_commit=True)),
			patch.object(frappe.db, "commit", commit),
			patch.object(frappe.db, "rollback"),
			patch("frappe.log_error") as log_error,
		):
			runner.run()  # raising would make execute_job run the turn again

		self.assertEqual([(e[0], e[2]) for e in self.events], [("complete", True), ("error", False)])
		self.assertEqual(self.statuses(), ["error"])
		self.assertFalse(AISession.is_session_running(self.session_id))
		# the failure is in the Error Log, as the job wrapper's would have been
		self.assertEqual(log_error.call_args.args[0], "AgentRunner.run")
		self.assertIn("QueryDeadlockError", log_error.call_args.args[1])

	def test_a_last_resort_that_fails_itself_still_ends_the_turn(self):
		from builder.ai import llm

		cases = {
			"its own commit fails": nullcontext(),
			"its message fails": patch.object(llm, "user_facing_error", side_effect=RuntimeError),
		}
		for case, failing in cases.items():
			self.events = []
			runner = self.runner()
			with (
				self.subTest(case),
				patch.object(runner, "run_turn", lambda started: runner.emit("complete", after_commit=True)),
				patch.object(frappe.db, "commit", MagicMock(side_effect=frappe.QueryDeadlockError)),
				patch.object(frappe.db, "rollback"),
				failing,
			):
				runner.run()  # raising would make execute_job run the turn again

				self.assertEqual(self.events[-1][0::2], ("error", False))
				self.assertFalse(AISession.is_session_running(self.session_id))

	def test_a_turn_that_ends_without_an_event_sends_an_error(self):
		runner = self.runner()
		with patch.object(runner, "run_turn"), patch.object(frappe.db, "commit"):
			runner.run()

		self.assertEqual([e[0] for e in self.events], ["error"])
		self.assertEqual(self.statuses(), ["error"])

	def test_the_end_event_is_sent_before_the_session_is_free(self):
		from frappe.realtime import flush_realtime_log, publish_realtime

		order = []
		runner = self.runner()
		end_run = AISession.end_run
		with (
			patch.object(runner, "run_turn", lambda started: runner.emit("complete", after_commit=True)),
			patch("frappe.publish_realtime", publish_realtime),
			patch("frappe.realtime.emit_via_redis", lambda event, *a: order.append(event)),
			patch.object(frappe.db, "commit", flush_realtime_log),
			patch.object(AISession, "end_run", lambda *a: (order.append("free"), end_run(*a))),
		):
			runner.run()

		sent = [o for o in order if o == "free" or o.startswith("ai_chat_")]
		self.assertEqual(sent, [f"ai_chat_complete_{self.session_id}", "free"])


class TestCanvasEvents(FrappeTestCase):
	"""An editor that reloads the draft must find in it every op it was sent: canvas ops wait for
	the commit that saves them."""

	def setUp(self):
		self.batches = []
		keep(self, patch("frappe.publish_realtime", self.record))
		self.runner = AgentRunner("hi", "m", "k", session_id="s")
		self.runner.tree = WorkingTree(None)

	def record(self, event, message=None, after_commit=False, **kwargs):
		if event.startswith("ai_chat_tool_batch"):
			self.batches.append(([op["tool_name"] for op in message["operations"]], after_commit))

	def test_ops_a_server_tool_queued_wait_for_the_commit(self):
		root = {"blockId": "root", "element": "div", "children": []}
		self.runner.queue_client_op({"tool_name": "set_page_blocks", "args": {"blocks": root}})

		self.runner.drain_queued_ops()

		self.assertEqual(self.batches, [(["set_page_blocks"], True)])

	def test_a_generated_page_waits_for_the_commit(self):
		op = {"tool_name": "generate_page", "args": {"blocks": [{"blockId": "root", "element": "div"}]}}
		with (
			patch.object(self.runner, "op_kind", return_value="artifact"),
			patch.object(self.runner, "run_generation_step", return_value=("Built.", [op])),
		):
			self.runner.run_op(op, {})

		self.assertEqual(self.batches, [(["generate_page"], True)])

	def test_a_script_the_server_applied_waits_for_the_commit(self):
		op = {"tool_name": "set_page_script", "args": {"script_name": "reveal", "script": "1"}}
		with (
			patch.object(self.runner, "op_kind", return_value="server"),
			patch.object(self.runner, "run_handler", return_value="Saved the script."),
		):
			self.runner.run_op(op, {})

		self.assertEqual(self.batches, [(["set_page_script"], True)])

	def test_a_plugin_load_goes_at_once(self):
		from builder.ai.agent.tools import plugins

		doc = SimpleNamespace(plugin="p", label="P", version="1", name="p")
		with (
			patch.object(plugins, "load_op", return_value={"tool_name": "load_plugin", "args": {}}),
			patch.object(plugins, "wait_for_report", return_value={}),
			patch.object(plugins, "describe_report", return_value="Loaded."),
			patch.object(frappe.db, "commit"),
		):
			plugins.load_in_editor(self.runner, doc)

		self.assertEqual(self.batches, [(["load_plugin"], False)])
