from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from rq.timeouts import JobTimeoutException

from builder.ai import llm
from builder.ai.agent import clock
from builder.ai.agent.clock import OutOfTime, TurnClock
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.page_writer import load_page_root
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import chunk, heading, make_page, tool_call


class APIConnectionError(Exception):
	"""Named as litellm's, which wraps a timeout RQ raises inside a stream read."""


def timeout_wrapped_by_the_provider() -> APIConnectionError:
	try:
		try:
			raise JobTimeoutException("Task exceeded maximum timeout value (600 seconds)")
		except JobTimeoutException as timeout:
			raise APIConnectionError(str(timeout))  # implicitly chained, as litellm does
	except APIConnectionError as wrapped:
		return wrapped


class TestTurnClock(UnitTestCase):
	def test_a_round_starts_only_while_the_longest_one_so_far_still_fits(self):
		turn = TurnClock(600)
		with patch.object(clock.time, "monotonic", return_value=turn.deadline - 600):
			turn.start_round()
		with patch.object(clock.time, "monotonic", return_value=turn.deadline - 400):
			turn.start_round()  # the first round took 200 s, and 400 are left
		with patch.object(clock.time, "monotonic", return_value=turn.deadline - 150):
			self.assertRaises(OutOfTime, turn.start_round)

	def test_a_long_round_holds_back_no_more_than_a_slow_model_needs(self):
		turn = TurnClock(1500)
		with patch.object(clock.time, "monotonic", return_value=turn.deadline - 1500):
			turn.start_round()
		with patch.object(clock.time, "monotonic", return_value=turn.deadline - 600):
			turn.start_round()  # a 900 s page build came before; 600 s still take a round
		self.assertEqual(turn.longest_round, 900)

	def test_a_page_build_starts_only_with_room_for_a_whole_one(self):
		turn = TurnClock(clock.GENERATION_RESERVE + 30)
		turn.start_generation()
		with patch.object(clock.time, "monotonic", return_value=turn.deadline - clock.GENERATION_RESERVE + 1):
			self.assertRaises(OutOfTime, turn.start_generation)


class TestJobTimeout(UnitTestCase):
	def test_the_jobs_timeout_is_known_however_the_provider_wraps_it(self):
		self.assertTrue(llm.is_job_timeout(timeout_wrapped_by_the_provider()))
		self.assertFalse(llm.is_job_timeout(APIConnectionError("connection reset")))

	def test_the_jobs_timeout_is_never_retried(self):
		self.assertFalse(llm.is_retryable(timeout_wrapped_by_the_provider()))
		self.assertTrue(llm.is_retryable(APIConnectionError("connection reset")))

	def test_the_loop_ends_its_turn_before_the_job_times_out(self):
		for level in (None, *llm.Effort.LEVELS):
			effort = llm.Effort(level)
			# one stalled read past the budget still leaves the wrap-up inside the job
			self.assertEqual(
				effort.job_timeout - effort.turn_budget, effort.stall_timeout + llm.Effort.WRAP_UP
			)
			# a slow model's page build (6 min) and a few 3-minute rounds fit
			self.assertGreaterEqual(effort.turn_budget, 25 * 60)


class TestOutOfTimeTurn(IntegrationTestCase):
	"""A turn that runs out of time keeps what it did and says how to go on, instead of
	being killed with the chat left working."""

	def setUp(self):
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Atlas", f"turn-clock-{tag}", [heading("tchead", "Remapping")])
		self.session_id = AISession.create().name
		self.runner = AgentRunner(
			"make it bolder",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(self.page))),
			session_id=self.session_id,
		)

	def run_turn(self, complete) -> dict:
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
			patch.object(frappe.db, "commit"),
		):
			self.runner.run()
		return AISession.get(self.session_id).get_messages()[-1]

	def run_out(self) -> None:
		self.runner.clock.deadline = 0  # monotonic time is never this early

	def assert_ended_with_an_offer_to_continue(self, saved: dict) -> None:
		self.assertEqual(saved["metadata"]["status"], "complete")
		self.assertEqual(saved["metadata"]["debug"]["stopReason"], "time_limit")
		self.assertIn("ran out of time", saved["content"])
		self.assertEqual(saved["metadata"]["suggestions"][0], "Continue")

	def test_a_round_that_cannot_fit_is_not_started_and_the_work_done_stays(self):
		calls = []

		def edit_then_run_out(*args, **kwargs):
			calls.append(1)
			yield chunk(
				tool_calls=[tool_call("edit_page", {"ops": '@tchead "Remapping the World"'})],
				finish_reason="tool_calls",
			)
			self.run_out()

		saved = self.run_turn(edit_then_run_out)

		self.assertEqual(len(calls), 1)
		self.assert_ended_with_an_offer_to_continue(saved)
		self.assertEqual(load_page_root(self.page)["children"][0]["innerHTML"], "Remapping the World")
		self.assertFalse(AISession.is_session_running(self.session_id))

	def test_a_stream_past_the_budget_stops_without_a_retry(self):
		stream = MagicMock()

		def chunks():
			yield chunk(content="Reworking the hero")
			self.run_out()
			yield chunk(content=" and the map legend")

		stream.__iter__.return_value = chunks()

		saved = self.run_turn(lambda *a, **k: stream)

		stream.close.assert_called_once()
		self.assertEqual(self.runner.stream_retries, 0)
		self.assert_ended_with_an_offer_to_continue(saved)

	def test_the_jobs_own_timeout_ends_the_turn_instead_of_a_retry(self):
		calls = []

		def time_out(*args, **kwargs):
			calls.append(1)
			raise timeout_wrapped_by_the_provider()

		saved = self.run_turn(time_out)

		self.assertEqual(len(calls), 1)
		self.assert_ended_with_an_offer_to_continue(saved)

	def test_a_page_build_that_cannot_finish_in_time_is_left_for_the_next_turn(self):
		def build(*args, **kwargs):
			self.runner.clock.deadline = clock.time.monotonic() + 60
			return iter(
				[
					chunk(
						tool_calls=[tool_call("generate_page", {"brief": "A fantasy-novel world map"})],
						finish_reason="tool_calls",
					)
				]
			)

		self.runner.attached_skills.add("new-page")
		with patch.object(AgentRunner, "require_skill", return_value=None):
			with patch("builder.ai.agent.tools.generate.generate_page_markup") as generate:
				saved = self.run_turn(build)

		generate.assert_not_called()
		self.assert_ended_with_an_offer_to_continue(saved)
