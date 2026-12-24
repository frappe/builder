from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.thinking import RoundThinking
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import chunk, heading, make_page, tool_call

CLAUDE = "anthropic/claude-opus-5-6"


def thinking(*blocks, tool_calls=None, finish_reason=None):
	"""A streamed chunk carrying thinking blocks as litellm hands them over."""
	delta = SimpleNamespace(
		content=None, tool_calls=tool_calls, reasoning_content=None, thinking_blocks=list(blocks)
	)
	return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)], usage=None)


def text(piece: str) -> dict:
	return {"type": "thinking", "thinking": piece}


def signed(signature: str, joined: str = "") -> dict:
	return {"type": "thinking", "thinking": joined, "signature": signature}


class TestRoundThinking(UnitTestCase):
	def test_each_block_is_its_own_text_and_signature(self):
		thought = RoundThinking()
		for delta in (
			thinking(text("Hero first, "), text("then the classes.")).choices[0].delta,
			# litellm's signature chunk repeats the text of every block so far
			thinking(signed("sig-1", "Hero first, then the classes.")).choices[0].delta,
			thinking({"type": "redacted_thinking", "data": "opaque"}).choices[0].delta,
			chunk(content="Building it now.").choices[0].delta,
			thinking(text("Footer last."), signed("sig-2", "Hero first, ... Footer last.")).choices[0].delta,
		):
			thought.read(delta)

		self.assertEqual(
			thought.blocks,
			[
				{"type": "thinking", "thinking": "Hero first, then the classes.", "signature": "sig-1"},
				{"type": "redacted_thinking", "data": "opaque"},
				{"type": "thinking", "thinking": "Footer last.", "signature": "sig-2"},
			],
		)


class TestThinkingAcrossRounds(IntegrationTestCase):
	def setUp(self):
		# the turn commits (AgentRunner.checkpoint); patched out so the test's rollback removes what it made
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Studio", f"round-thinking-{tag}", [heading("studiohead", "Stillwater")])
		self.sent = []

	def run_turn(self, model: str) -> list[dict]:
		"""Round one thinks and calls a tool; round two answers. Returns what round two was sent."""
		rounds = [
			[
				thinking(text("Check the heading "), text("before editing.")),
				thinking(
					signed("sig-1"), tool_calls=[tool_call("look_around", {})], finish_reason="tool_calls"
				),
			],
			[chunk(content="Done.", finish_reason="stop")],
		]

		def model_call(_model, messages, *args, **kwargs):
			self.sent.append([dict(m) for m in messages])
			return iter(rounds.pop(0))

		runner = AgentRunner(
			"tidy the page",
			model,
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(self.page))),
			session_id=AISession.create().name,
		)
		with (
			patch.object(llm, "complete_with_tools", model_call),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return self.sent[-1]

	def tool_round(self, messages: list[dict]) -> dict:
		return next(m for m in messages if m["role"] == "assistant" and m.get("tool_calls"))

	def test_claude_gets_its_signed_thinking_back_with_the_tool_call(self):
		round_two = self.tool_round(self.run_turn(CLAUDE))

		self.assertEqual(round_two["tool_calls"][0]["function"]["name"], "look_around")
		self.assertEqual(
			round_two["thinking_blocks"],
			[{"type": "thinking", "thinking": "Check the heading before editing.", "signature": "sig-1"}],
		)

	def test_a_route_that_takes_no_thinking_back_is_sent_none(self):
		self.assertNotIn("thinking_blocks", self.tool_round(self.run_turn("openai/gpt-6.1-sol")))
