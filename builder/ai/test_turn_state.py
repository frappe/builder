import threading
import time
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import locks, turn_state
from builder.ai.agent.loop import AgentRunner
from builder.ai.session import AISession
from builder.ai.test_agent_jobs import chat_session
from builder.ai.turn_state import Heartbeat, TurnState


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

	def runner(self) -> AgentRunner:
		return AgentRunner("hi", "m", "k", session_id=self.session_id)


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
