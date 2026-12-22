"""What a turn costs in a host's credits: its calls on the site keys add up while it runs, the chat hears
each change (ai_chat_credits), and the turn's last message keeps the total (credits_used)."""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.site_key import Charge, counting_credits, prompt_size
from builder.ai.test_page_changes import ScriptedModel, heading, make_page

KEY = "operator-key-0123456789"
MODEL = "anthropic/claude-opus-5-5"
MESSAGES = [{"role": "user", "content": "x" * 3000}]  # about 1,000 tokens, at 3 characters a token
# what a call holds, in credits: its prompt and the 1,000 tokens it may write
HELD = (prompt_size([MESSAGES, []])[0] + 1000) / 1000


def reported(prompt=1000, completion=200):
	return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, prompt_tokens_details=None)


class CountingMeter:
	"""A host that counts in credits: one for every 1,000 tokens."""

	def __init__(self, total=500):
		self.total = total
		self.used = 0.0

	def reserve(self, tokens, model=None):
		meter = self

		class Hold:
			held_credits = tokens / 1000

			def settle(self, usage):
				used = (usage.prompt_tokens + usage.completion_tokens) / 1000
				meter.used += used
				return used

		return Hold()

	def check(self):
		pass

	def status(self):
		return {"credits": {"left": round(self.total - self.used, 2), "total": self.total}}


class TokenMeter(CountingMeter):
	"""A host that counts tokens only: no credits on its holds, nothing back from a settle."""

	def reserve(self, tokens, model=None):
		return SimpleNamespace(settle=lambda usage: None)

	def status(self):
		return {"percent_left": 90}


class TestTurnCredits(IntegrationTestCase):
	def setUp(self):
		self.updates = []
		self.enterContext(patch("builder.ai.site_key.is_site_key", side_effect=lambda key: key == KEY))

	def charge(self, meter, key=KEY):
		with patch("builder.ai.site_key.allowance", return_value=meter):
			return Charge.open(key, MESSAGES, {"max_tokens": 1000}, model=MODEL)

	def test_a_call_holds_then_settles_in_the_turn_s_credits(self):
		meter = CountingMeter()
		with counting_credits(self.updates.append) as tally:
			charge = self.charge(meter)
			charge.settle(reported())
		self.assertEqual(
			self.updates,
			[
				{"used": 0.0, "held": round(HELD, 2), "left": 500, "total": 500},
				{"used": 1.2, "held": 0.0, "left": 498.8, "total": 500},
			],
		)
		self.assertEqual(tally.used_credits, 1.2)

	def test_calls_side_by_side_hold_together(self):
		with counting_credits(self.updates.append) as tally:
			first, second = self.charge(CountingMeter()), self.charge(CountingMeter())
			self.assertAlmostEqual(tally.held, 2 * HELD)
			first.settle(reported())
			second.settle(reported(prompt=500, completion=100))
		self.assertEqual((tally.held, tally.used_credits), (0.0, 1.8))

	def test_a_call_outside_a_turn_is_charged_and_counted_nowhere(self):
		meter = CountingMeter()
		charge = self.charge(meter)
		charge.settle(reported())
		self.assertEqual(meter.used, 1.2)
		self.assertIsNone(charge.tally)

	def test_a_host_that_counts_no_credits_is_not_counted(self):
		with counting_credits(self.updates.append) as tally:
			self.charge(TokenMeter()).settle(reported())
		self.assertEqual(self.updates, [])
		self.assertIsNone(tally.used_credits)

	def test_a_call_on_a_member_s_own_key_costs_the_turn_nothing(self):
		with counting_credits(self.updates.append) as tally:
			self.assertIsNone(self.charge(CountingMeter(), key="members-own-key"))
		self.assertEqual(self.updates, [])
		self.assertIsNone(tally.used_credits)

	def test_a_broken_status_still_tells_what_the_turn_used(self):
		meter = CountingMeter()
		meter.status = lambda: 1 / 0
		with counting_credits(self.updates.append):
			self.charge(meter).settle(reported())
		self.assertEqual(self.updates[-1], {"used": 1.2, "held": 0.0, "left": None, "total": None})


class ChargingModel(ScriptedModel):
	"""Each round is a call paid with the site key, as llm.complete_with_tools makes it."""

	def __call__(self, *args, **kwargs):
		if self.rounds and not isinstance(self.rounds[0], BaseException):
			Charge.open(KEY, MESSAGES, {"max_tokens": 1000}, model=MODEL).settle(reported())
		return super().__call__(*args, **kwargs)


class TestTurnCreditsInATurn(IntegrationTestCase):
	def setUp(self):
		for method in ("commit", "rollback"):
			patcher = patch.object(frappe.db, method)
			patcher.start()
			self.addCleanup(patcher.stop)
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"tc-home-{tag}", [heading("tchead1", "Welcome")])
		self.session_id = AISession.create().name
		self.sent = []
		self.enterContext(patch("builder.ai.site_key.is_site_key", side_effect=lambda key: key == KEY))

	def turn(self, meter, *rounds) -> AgentRunner:
		runner = AgentRunner(
			"make it warmer",
			"m",
			KEY,
			workspace=PageWorkspace(ScreenContext(page_home(self.page))),
			session_id=self.session_id,
		)
		with (
			patch.object(llm, "complete_with_tools", ChargingModel(*rounds)),
			patch("builder.ai.site_key.allowance", return_value=meter),
			patch(
				"frappe.publish_realtime",
				side_effect=lambda event, message, **kw: self.sent.append((event, message)),
			),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return runner

	def last_message(self) -> dict:
		return AISession.get(self.session_id).get_messages()[-1]

	def credit_events(self) -> list[dict]:
		return [message for event, message in self.sent if event == "ai_chat_credits"]

	def test_the_chat_hears_each_call_and_the_reply_keeps_the_total(self):
		self.turn(CountingMeter(), [("read_page", {"ref": "@tchead1"})], "Done.")
		events = self.credit_events()
		self.assertEqual(len(events), 4)  # two calls: held, then settled, each
		self.assertEqual(events[0]["session_id"], self.session_id)
		self.assertEqual(
			{k: events[-1][k] for k in ("used", "held", "left", "total")},
			{"used": 2.4, "held": 0.0, "left": 497.6, "total": 500},
		)
		self.assertEqual(self.last_message()["metadata"]["credits_used"], 2.4)

	def test_a_turn_that_fails_keeps_what_it_used(self):
		self.turn(CountingMeter(), [("read_page", {"ref": "@tchead1"})], RuntimeError("the model went away"))
		metadata = self.last_message()["metadata"]
		self.assertEqual(metadata["status"], "error")
		self.assertEqual(metadata["credits_used"], 1.2)

	def test_a_host_without_credits_leaves_the_turn_as_it_was(self):
		self.turn(TokenMeter(), "Done.")
		self.assertEqual(self.credit_events(), [])
		self.assertNotIn("credits_used", self.last_message()["metadata"])
