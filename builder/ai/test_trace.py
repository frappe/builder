import copy
import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai import llm
from builder.ai.agent.loop import CUT_OFF_CALL, AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.workspace import AgentWorkspace
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import chunk, heading, make_page, texts, tool_call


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


class TestCutOffCall(IntegrationTestCase):
	def setUp(self):
		tag = frappe.generate_hash(length=6)
		plans = [heading("cuthead1", "Starter"), heading("cuthead2", "Pro"), heading("cuthead3", "Team")]
		self.page = make_page("Plans", f"cut-off-{tag}", plans)
		self.session_id = AISession.create().name
		self.sent = []

	def complete(self, *args, **kwargs):
		self.sent.append(copy.deepcopy(args[1]))
		if len(self.sent) > 1:
			return iter([chunk(content="Done.", finish_reason="stop")])
		whole = tool_call("edit_page", {"ops": '@cuthead1 "Starter: $9"'}, 0)
		cut = tool_call("edit_page", {"ops": '@cuthead2 "Pro: $29"\n@cuthead3 "Team: $99"'}, 1)
		# stopped at a line end: json_repair closes it into a shorter script that still runs
		cut.function.arguments = cut.function.arguments[: cut.function.arguments.index("@cuthead3")]
		return iter([chunk(tool_calls=[whole, cut], finish_reason="length")])

	def test_holds_back_the_call_the_output_limit_cut_off(self):
		runner = AgentRunner(
			"set the prices",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(self.page))),
			session_id=self.session_id,
		)
		with (
			patch.object(llm, "complete_with_tools", self.complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
			patch.object(frappe.db, "commit"),
		):
			runner.run()

		self.assertEqual(texts(self.page), {"cuthead1": "Starter: $9", "cuthead2": "Pro", "cuthead3": "Team"})
		results = [m["content"] for m in self.sent[1] if m.get("role") == "tool"]
		self.assertEqual(results, ["Applied 1 op(s).", CUT_OFF_CALL])
		cut = next(m for m in self.sent[1] if m.get("tool_calls"))["tool_calls"][1]
		# sent back as JSON a provider can read, not as the arguments cut off mid-string
		self.assertIn("@cuthead2", json.loads(cut["function"]["arguments"])["ops"])
