import json

from frappe.tests import UnitTestCase

from unittest.mock import patch

from builder.ai.agent.loop import TRUNCATED_TOOL_CALL_RESULT, AgentRunner
from builder.ai.agent.workspace import AgentWorkspace
from builder.ai.screen import ScreenContext


class TestTraceRedaction(UnitTestCase):
	def recorded_args(self, args: dict) -> str:
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		runner.record_round(0, [{"tool_name": "write_page_data_script", "args": args}], "")
		return runner.trace[0]["tools"][0]["args"]

	def test_keeps_credentials_out_of_the_saved_trace(self):
		script = 'client = FrappeClient("https://x.io", api_key="b478a32c", api_secret="e292f174")'

		saved = self.recorded_args({"script": script, "headers": {"Authorization": "token abc:def"}})

		for secret in ("b478a32c", "e292f174", "abc:def"):
			self.assertNotIn(secret, saved)
		self.assertIn('api_key=\\"[redacted]', saved)

	def test_leaves_ordinary_args_alone(self):
		args = {"token_name": "brand-ink", "value": "#111111", "script": "const secretSauce = 1;"}

		self.assertEqual(self.recorded_args(args), json.dumps(args))


class TestOutOfRoom(UnitTestCase):
	def test_nudges_a_step_that_thought_until_max_tokens(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		runner.finish_reasons = ["length"]

		self.assertEqual([runner.ran_out_of_room("") for _ in range(3)], [True, True, False])

	def test_lets_a_finished_or_spoken_step_end_the_turn(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		runner.finish_reasons = ["stop"]
		self.assertFalse(runner.ran_out_of_room(""))

		runner.finish_reasons = ["length"]
		self.assertFalse(runner.ran_out_of_room("Here is what I changed."))

	def test_rejects_tool_calls_when_step_hit_output_limit(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		ops = [{"tool_name": "edit_page", "args": {"ops": '@card1 "Starter"'}}]

		results = runner.reject_truncated_round(ops)

		self.assertEqual(results, [TRUNCATED_TOOL_CALL_RESULT])

	def test_run_turn_skips_truncated_tool_round_and_reports_cutoff_to_model(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		seen_messages: list[list[dict]] = []
		rounds = iter(
			[
				(
					[{"tool_name": "edit_page", "args": {"ops": '@card1 "Starter"'}}],
					"",
					[
						{
							"id": "call_1",
							"type": "function",
							"function": {"name": "edit_page", "arguments": '{"ops": "@card1 \"Starter\"'},
						}
					],
					"length",
				),
				([], "Done after retrying.", [], "stop"),
			]
		)

		def fake_call(messages):
			seen_messages.append([dict(m) for m in messages])
			ops, text, raw_calls, reason = next(rounds)
			runner.finish_reasons.append(reason)
			return ops, text, raw_calls

		with (
			patch.object(runner, "build_messages", return_value=[{"role": "user", "content": "hi"}]),
			patch.object(runner, "call_tool_llm", side_effect=fake_call),
			patch.object(runner, "run_round") as run_round_mock,
			patch.object(runner, "checkpoint"),
			patch.object(runner, "commit_round_text"),
			patch.object(runner, "flush_pending_images"),
			patch.object(runner, "read_notes"),
			patch.object(runner, "read_screen_move"),
			patch.object(runner, "finish_turn"),
			patch.object(runner, "is_cancelled", return_value=False),
		):
			runner.run_turn(0.0)

		run_round_mock.assert_not_called()
		tool_msgs = [m["content"] for m in seen_messages[-1] if m.get("role") == "tool"]
		self.assertEqual(tool_msgs, [TRUNCATED_TOOL_CALL_RESULT])
