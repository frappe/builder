import json
from unittest.mock import patch

from frappe.tests import UnitTestCase

from builder.ai import llm
from builder.ai.agent.loop import CUT_OFF_CALL, AgentRunner
from builder.ai.agent.workspace import AgentWorkspace
from builder.ai.screen import ScreenContext
from builder.ai.test_page_changes import chunk, tool_call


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

	def test_runs_only_complete_calls_when_the_round_hits_the_output_limit(self):
		runner = AgentRunner("hi", model="m", api_key="k", workspace=AgentWorkspace(ScreenContext("test")))
		cut = tool_call("read_skill", {"name": "page-edit"})
		cut.function.arguments = cut.function.arguments[:-2]
		whole = tool_call("read_skill", {"name": "data-scripts"}, index=1)
		stream = iter([chunk(tool_calls=[cut, whole], finish_reason="length")])
		with (
			patch.object(llm, "complete_with_tools", return_value=stream),
			patch.object(runner.events, "emit"),
			patch.object(runner, "run_handler", return_value="Read.") as handler,
		):
			ops, _, raw_calls = runner.stream_tool_round([])
			results = runner.run_round(ops)

		handler.assert_called_once()
		self.assertEqual(results, [CUT_OFF_CALL, "Read."])
		self.assertEqual(json.loads(raw_calls[0]["function"]["arguments"]), {"name": "page-edit"})
