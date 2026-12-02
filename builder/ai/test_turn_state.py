import json
import threading
import time
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import api, llm, locks, turn_state
from builder.ai.agent.loop import AgentRunner, run_agent_job
from builder.ai.session import AISession
from builder.ai.test_agent_jobs import chat_session
from builder.ai.test_page_changes import chunk
from builder.ai.turn_state import Heartbeat, TurnState
from builder.ai.turns import TurnQueue


class TurnStateTestCase(FrappeTestCase):
	def setUp(self):
		self.page, self.session_id = chat_session()
		self.addCleanup(self.forget, self.session_id)
		self.events = []
		self.enterContext(patch("frappe.publish_realtime", self.record_event))

	def record_event(self, event, message=None, after_commit=False, **kwargs):
		if event.startswith("ai_chat_"):
			self.events.append(event.removeprefix("ai_chat_").rsplit("_", 1)[0])

	@staticmethod
	def forget(session_id: str):
		cache = frappe.cache()
		cache.delete(
			cache.make_key(locks.session_key(session_id)),
			*TurnState.keys(session_id),
			TurnState.stops(session_id),
		)

	def start_turn(self) -> str:
		"""A turn as its job starts it: the session lock, then the record and the first beat."""
		token = AISession.start_run(self.session_id)
		TurnState.running(self.session_id, token, 600)
		return token

	def stop_beating(self):
		frappe.cache().delete(TurnState.keys(self.session_id)[1])

	def lock(self) -> str | None:
		cache = frappe.cache()
		token = cache.get(cache.make_key(locks.session_key(self.session_id)))
		return token.decode() if token else None

	def runner(self, ticket: str | None = None) -> AgentRunner:
		return AgentRunner("hi", "m", "k", session_id=self.session_id, turn_ticket=ticket)


class TestLiveness(TurnStateTestCase):
	def test_a_turn_whose_job_beats_is_running(self):
		self.start_turn()

		self.assertTrue(AISession.is_session_running(self.session_id))
		self.assertEqual(TurnState.status(self.session_id), "running")

	def test_a_turn_whose_job_stopped_beating_is_over_and_frees_its_session(self):
		token = self.start_turn()
		self.stop_beating()

		self.assertFalse(AISession.is_session_running(self.session_id))
		self.assertIsNone(self.lock())
		self.assertIsNone(TurnState.read(self.session_id))
		# what a dead job held is free for the next turn
		self.assertIsNotNone(AISession.start_run(self.session_id))
		self.assertNotEqual(self.lock(), token)

	def test_the_reap_frees_the_page_locks_the_dead_job_held(self):
		token = AISession.start_run(self.session_id)
		runner = self.runner()
		runner.turn_record = TurnState.running(self.session_id, token, 600)
		self.addCleanup(frappe.cache().delete, frappe.cache().make_key(locks.page_key(self.page)))
		runner.load_page(self.page)
		self.stop_beating()

		self.assertFalse(AISession.is_session_running(self.session_id))
		self.assertTrue(locks.acquire(locks.page_key(self.page), 60))

	def test_the_reap_never_frees_a_newer_holders_lock(self):
		self.start_turn()
		self.stop_beating()
		# the dead turn's lock lapsed and a newer turn took the session, its record not yet written
		cache = frappe.cache()
		cache.set(cache.make_key(locks.session_key(self.session_id)), "newer", ex=600)

		self.assertTrue(AISession.is_session_running(self.session_id))
		self.assertEqual(self.lock(), "newer")

	def test_a_lock_without_a_heartbeat_still_counts_as_running(self):
		# a turn started by code from before the heartbeat writes no record
		token = AISession.start_run(self.session_id)
		self.assertTrue(AISession.is_session_running(self.session_id))
		# nor does a turn between taking the lock and writing its record
		frappe.cache().set(TurnState.keys(self.session_id)[0], '{"state": "queued"}', ex=600)
		self.assertTrue(AISession.is_session_running(self.session_id))
		self.assertEqual(self.lock(), token)

	def test_a_redis_error_reads_as_the_lock_says(self):
		AISession.start_run(self.session_id)
		with patch.object(TurnState, "check", side_effect=ConnectionError):
			self.assertTrue(AISession.is_session_running(self.session_id))


class TestTheJobsRecord(TurnStateTestCase):
	def test_the_job_records_its_turn_while_it_runs_and_clears_it_after(self):
		seen = {}

		def run_turn(started):
			seen["record"] = TurnState.read(self.session_id)
			seen["running"] = AISession.is_session_running(self.session_id)
			runner.emit("complete", after_commit=True)

		runner = self.runner()
		with patch.object(runner, "run_turn", run_turn), patch.object(frappe.db, "commit"):
			runner.run()

		self.assertEqual(seen["record"]["token"], runner.run_token)
		self.assertEqual(seen["record"]["heartbeat"], 1)
		self.assertTrue(seen["running"])
		self.assertIsNone(TurnState.read(self.session_id))
		self.assertFalse(frappe.cache().exists(TurnState.alive_key(self.session_id)))

	def test_a_turn_that_has_sent_its_end_no_longer_counts_as_running(self):
		def end(started):
			runner.emit("complete", after_commit=True)

		def fail(started):
			raise RuntimeError("boom")

		for run_turn in (end, fail):
			seen = []

			def sent(event, *args, **kwargs):
				if event.startswith("ai_chat_"):
					seen.append((AISession.is_session_running(self.session_id), self.lock() is not None))

			runner = self.runner()
			with (
				self.subTest(run_turn=run_turn.__name__),
				patch.object(runner, "run_turn", run_turn),
				patch("frappe.publish_realtime", sent),
				# the end event goes out with the commit
				patch.object(frappe.db, "commit", lambda *a, **k: sent("ai_chat_complete")),
				patch.object(frappe.db, "rollback"),
			):
				runner.run()

				# the chat reloads on the end event, while the job still holds the lock
				self.assertEqual(seen[-1], (False, True))

	def test_a_job_that_dies_after_sending_its_end_frees_its_lock(self):
		token = self.start_turn()
		TurnState.ending(self.session_id, {**TurnState.read(self.session_id)}, 600)
		self.assertFalse(AISession.is_session_running(self.session_id))
		self.assertEqual(self.lock(), token)

		self.stop_beating()

		self.assertFalse(AISession.is_session_running(self.session_id))
		self.assertIsNone(self.lock())

	def test_a_duplicate_job_leaves_the_running_turns_record_alone(self):
		token = self.start_turn()
		before = TurnState.read(self.session_id)

		self.runner().run()

		self.assertEqual(self.events, ["error"])
		self.assertEqual(TurnState.read(self.session_id), before)
		self.assertEqual(self.lock(), token)

	def test_a_turn_ending_leaves_a_turn_queued_meanwhile(self):
		token = self.start_turn()
		queued = '{"state": "queued"}'
		frappe.cache().set(TurnState.keys(self.session_id)[0], queued, ex=600)

		TurnState.end(self.session_id, token)

		self.assertEqual(TurnState.read(self.session_id), {"state": "queued"})

	def test_a_turn_taken_for_dead_ending_leaves_the_next_turn_beating(self):
		stale = self.start_turn()
		self.stop_beating()  # its beat went missing, and a look at the session reaped it
		self.assertFalse(AISession.is_session_running(self.session_id))
		self.start_turn()

		TurnState.end(self.session_id, stale)  # the first job was alive after all, and finishes

		self.assertTrue(frappe.cache().exists(TurnState.alive_key(self.session_id)))
		self.assertTrue(AISession.is_session_running(self.session_id))

	def test_a_redis_error_never_fails_the_turn(self):
		runner = self.runner()
		with (
			patch.object(TurnState, "keys", side_effect=ConnectionError),
			patch.object(Heartbeat, "__init__", side_effect=ConnectionError),
			patch.object(runner, "run_turn", lambda started: runner.emit("complete")),
			patch.object(frappe.db, "commit"),
		):
			runner.run()

		self.assertEqual(self.events, ["complete"])


class TestHeartbeat(TurnStateTestCase):
	def beats(self) -> list[threading.Thread]:
		return [t for t in threading.enumerate() if t.name == f"bob-heartbeat-{self.session_id}"]

	def test_it_keeps_the_alive_key_fresh_until_stopped(self):
		with patch.object(turn_state, "HEARTBEAT_EVERY", 0.02):
			heartbeat = Heartbeat.start(self.session_id)
			try:
				deadline = time.monotonic() + 2
				while not frappe.cache().exists(TurnState.alive_key(self.session_id)):
					self.assertLess(time.monotonic(), deadline, "the heartbeat never beat")
					time.sleep(0.01)
			finally:
				heartbeat.stop()

		self.assertEqual(self.beats(), [])

	def test_it_stops_with_the_turn_whether_it_finishes_or_raises(self):
		def finish(started):
			runner.emit("complete")

		def fail(started):
			raise RuntimeError("boom")

		for run_turn in (finish, fail):
			runner = self.runner()
			with (
				self.subTest(run_turn=run_turn.__name__),
				patch.object(runner, "run_turn", run_turn),
				patch.object(frappe.db, "commit"),
				patch.object(frappe.db, "rollback"),
			):
				runner.run()
				self.assertEqual(self.beats(), [])
				self.assertFalse(AISession.is_session_running(self.session_id))


class TestQueuedTurns(TurnStateTestCase):
	def setUp(self):
		super().setUp()
		self.enterContext(patch("frappe.enqueue"))
		self.enterContext(patch.object(TurnQueue, "goes_first", return_value=True))

	def queue_turn(self, ticket: str = "ticket"):
		TurnQueue.enqueue(ticket, 600, prompt="hi", session_id=self.session_id)
		frappe.db.after_commit.run()  # what a commit does once it lands

	def test_a_turn_is_queued_once_the_request_commits(self):
		TurnQueue.enqueue("ticket", 600, prompt="hi", session_id=self.session_id)
		self.assertEqual(TurnState.status(self.session_id), "idle")

		frappe.db.after_commit.run()  # what a commit does once it lands

		self.assertEqual(TurnState.status(self.session_id), "queued")
		self.assertFalse(AISession.is_session_running(self.session_id))  # run's 429 stays as it was

	def test_a_rolled_back_request_queues_nothing(self):
		TurnQueue.enqueue("ticket", 600, prompt="hi", session_id=self.session_id)
		frappe.db.rollback()
		frappe.db.after_commit.run()

		self.assertIsNone(TurnState.read(self.session_id))

	def test_a_failing_cache_never_fails_the_commit(self):
		TurnQueue.enqueue("ticket", 600, prompt="hi", session_id=self.session_id)
		with patch.object(TurnState, "keys", side_effect=ConnectionError):
			frappe.db.after_commit.run()

		self.assertIsNone(TurnState.read(self.session_id))

	def run_job(self, ticket: str, model=None):
		"""Run the turn's job as a worker would, with `model` for the model."""
		model = model or patch.object(
			llm, "complete_with_tools", side_effect=AssertionError("the model was called")
		)
		with model, patch.object(frappe.db, "commit"):
			self.runner(ticket).run()

	def statuses(self) -> list[str]:
		return [m["metadata"].get("status") for m in AISession.get(self.session_id).get_messages()]

	def test_stop_while_queued_ends_the_turn_before_any_model_call(self):
		self.queue_turn()

		self.assertEqual(api.cancel(self.session_id), {"status": "queued"})
		self.assertEqual(TurnState.status(self.session_id), "idle")

		def commit(*args, **kwargs):
			# the cancelled end goes out with this commit, and the chat reloads on it
			self.assertFalse(AISession.is_session_running(self.session_id))

		self.run_job("ticket", patch.object(frappe.db, "commit", commit))

		self.assertEqual(self.events, ["complete"])
		self.assertEqual(self.statuses(), ["cancelled"])
		self.assertIsNone(TurnState.read(self.session_id))
		self.assertIsNone(self.lock())

	def test_stop_then_a_new_send_stops_only_the_first_turn(self):
		self.queue_turn("first")
		self.assertEqual(api.cancel(self.session_id), {"status": "queued"})
		self.queue_turn("second")
		self.assertEqual(TurnState.status(self.session_id), "queued")

		self.run_job("first")

		# the chat shows the second turn: the first one's end would close its bubble
		self.assertEqual(self.events, [])
		self.assertEqual(self.statuses(), [])
		self.assertEqual(TurnState.status(self.session_id), "queued")
		self.assertIsNone(self.lock())

		reply = iter([chunk(content="Hi."), chunk(finish_reason="stop")])
		with patch.object(AgentRunner, "maybe_name_session"):
			self.run_job("second", patch.object(llm, "complete_with_tools", return_value=reply))
		self.assertEqual(self.statuses(), ["complete"])

	def test_a_stopped_turn_starting_while_the_next_one_runs_leaves_it_alone(self):
		self.queue_turn("first")
		api.cancel(self.session_id)
		self.queue_turn("second")
		token = self.start_turn()
		AISession.queue_note(self.session_id, "and make it blue")
		self.addCleanup(AISession.clear_notes, self.session_id)

		self.run_job("first")

		self.assertEqual(self.events, [])  # no "Another AI request is still processing"
		self.assertEqual(self.lock(), token)
		self.assertTrue(AISession.is_session_running(self.session_id))
		self.assertEqual(AISession.pop_notes(self.session_id), ["and make it blue"])

	def test_stop_as_the_job_takes_the_session_still_ends_the_turn(self):
		self.queue_turn()
		self.assertTrue(TurnState.cancel_queued(self.session_id))

		# the stop lands after the job's first look, and before it records its turn
		with patch.object(TurnState, "stopped", return_value=None):
			self.run_job("ticket")

		self.assertEqual(self.events, ["complete"])
		self.assertEqual(self.statuses(), ["cancelled"])
		self.assertIsNone(self.lock())

	def test_stop_once_the_job_runs_goes_to_the_running_turn(self):
		self.queue_turn()
		self.start_turn()

		self.assertEqual(api.cancel(self.session_id), {"status": "ok"})
		self.assertTrue(self.runner().is_cancelled())
		self.addCleanup(self.runner().clear_cancel_flag)

	def test_stop_on_a_turn_whose_job_died_answers_at_once(self):
		self.start_turn()
		self.stop_beating()

		self.assertEqual(api.cancel(self.session_id), {"status": "not_running"})
		self.assertEqual(self.events, ["error"])
		self.addCleanup(self.runner().clear_cancel_flag)

	def test_a_job_that_cannot_start_its_turn_leaves_it_queued_no_more(self):
		self.queue_turn()

		with (
			patch.object(llm, "resolve_api_key", return_value="k"),
			patch("builder.ai.agent.loop.AgentRunner", side_effect=frappe.DoesNotExistError),
			self.assertRaises(frappe.DoesNotExistError),
		):
			run_agent_job("hi", "m", turn_ticket="ticket", session_id=self.session_id)

		self.assertEqual(TurnState.status(self.session_id), "idle")

	def test_a_job_turned_away_by_a_running_turn_leaves_it_queued_no_more(self):
		token = AISession.start_run(self.session_id)  # a turn from code without a record
		self.queue_turn()

		self.runner("ticket").run()

		self.assertEqual(self.events, ["error"])
		self.assertIsNone(TurnState.read(self.session_id))
		self.assertEqual(self.lock(), token)

	def test_a_duplicate_job_turned_away_leaves_the_next_turns_record(self):
		AISession.start_run(self.session_id)
		self.queue_turn("next")

		self.runner("duplicate").run()

		self.assertEqual(TurnState.read(self.session_id)["ticket"], "next")


class TestAQueuedTurnsJob(TurnStateTestCase):
	def queue(self, waited: int):
		TurnState.write_queued(self.session_id, 600, "ticket", "builder-ai-turn-1")
		record = TurnState.read(self.session_id)
		record["since"] -= waited
		frappe.cache().set(TurnState.keys(self.session_id)[0], json.dumps(record), ex=600)

	def job(self, enqueued: bool):
		return patch("frappe.utils.background_jobs.is_job_enqueued", return_value=enqueued)

	def test_a_turn_whose_job_is_gone_is_queued_no_more(self):
		self.queue(waited=turn_state.QUEUED_GRACE + 1)
		with self.job(enqueued=False) as asked:
			self.assertEqual(TurnState.status(self.session_id), "idle")

		asked.assert_called_once_with("builder-ai-turn-1")
		self.assertIsNone(TurnState.read(self.session_id))

	def test_a_turn_whose_job_waits_or_runs_stays_queued(self):
		self.queue(waited=turn_state.QUEUED_GRACE + 1)
		with self.job(enqueued=True):
			self.assertEqual(TurnState.status(self.session_id), "queued")

	def test_a_turn_queued_a_moment_ago_is_queued_before_its_job_is(self):
		self.queue(waited=0)
		with self.job(enqueued=False):
			self.assertEqual(TurnState.status(self.session_id), "queued")

	def test_the_record_names_the_job_queued(self):
		with patch("frappe.enqueue") as enqueue, patch.object(TurnQueue, "goes_first", return_value=True):
			TurnQueue.enqueue("ticket", 600, prompt="hi", session_id=self.session_id)
		frappe.db.after_commit.run()

		self.assertEqual(TurnState.read(self.session_id)["job"], enqueue.call_args.kwargs["job_id"])


class TestWhereTheTurnIs(TurnStateTestCase):
	def test_a_running_turn_mirrors_its_steps(self):
		runner = self.runner()
		runner.run_token = self.start_turn()
		runner.turn_record = TurnState.read(self.session_id)
		step = runner.add_step("tool", status="running", summary="Reading the page")
		runner.finish_step(step, summary="Read the page")

		turn = api.turn_status(self.session_id, reason="reconnect")

		self.assertEqual(turn["state"], "running")
		self.assertEqual(
			turn["steps"], [{"id": 0, "kind": "tool", "status": "done", "summary": "Read the page"}]
		)

	def test_the_mirrored_steps_are_capped(self):
		thought = "x" * 5000
		steps = [{"id": n, "kind": "thinking", "status": "done", "text": thought} for n in range(3)]
		kept = turn_state.capped(steps)
		self.assertEqual([len(s["text"]) for s in kept], [turn_state.STEP_TEXT_CHARS + 1] * 2 + [5000])
		self.assertEqual(len(steps[0]["text"]), 5000)  # the turn's own steps are left whole

		many = [{"id": n, "kind": "thinking", "status": "done", "text": thought} for n in range(100)]
		kept = turn_state.capped(many)
		self.assertLessEqual(len(json.dumps(kept)), turn_state.RECORD_CHARS)
		self.assertEqual([s["id"] for s in kept], list(range(100)))
		self.assertEqual(kept[-1]["text"], thought)

	def test_turn_status_is_for_the_chats_own_user_only(self):
		other = frappe.get_doc(
			{"doctype": "Builder AI Session", "session_user": "Guest", "page": self.page}
		).insert(ignore_permissions=True)
		self.assertIn("System Manager", frappe.get_roles())

		self.assertRaises(frappe.PermissionError, api.turn_status, other.name)

	def test_turn_status_of_a_turn_that_is_over_logs_why_the_chat_asked(self):
		with self.assertLogs(turn_state.logger, "INFO") as logs:
			self.assertEqual(
				api.turn_status(self.session_id, reason="silence"), {"state": "idle", "steps": []}
			)
			api.turn_status(self.session_id, reason="<script>")

		self.assertIn("reason=silence state=idle", logs.output[0])
		self.assertIn("reason=other state=idle", logs.output[1])

	def test_the_chat_loads_with_its_queued_or_running_turn(self):
		def loaded():
			return api.get_ai_session(self.page, session_id=self.session_id)

		self.assertIsNone(loaded()["turn"])
		self.assertIsNone(api.blank_session(self.page, None)["turn"])

		TurnState.write_queued(self.session_id, 600)
		self.assertEqual(loaded()["turn"], {"state": "queued", "steps": []})
		self.assertFalse(loaded()["is_running"])

		self.start_turn()
		self.assertEqual(loaded()["turn"], {"state": "running", "steps": []})
		self.assertTrue(loaded()["is_running"])
