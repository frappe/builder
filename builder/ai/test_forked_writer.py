"""On Anthropic's API Bob writes a page himself, carrying on from the round that called generate_page. The
request repeats that round's tools, system prompt and messages byte for byte, so the prompt cache it wrote
is read back rather than written again, and Claude's thinking is sent back with the call it led to."""

import copy
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.page_request import BUILD_IT, WRITE_IT
from builder.ai.prompts import Prompts
from builder.ai.session import AISession, page_home
from builder.ai.test_anthropic_route import OPUS
from builder.ai.test_page_changes import make_page
from builder.ai.test_thinking_replay import PLAN, ClaudeStandIn

BRIEF = {"brief": "A page for a bakery"}
CALL = {"type": "tool_use", "id": "toolu_build", "name": "generate_page", "input": BRIEF}
PAGE = 'section\n  h1 "Crumb"\n'
WRITING = {"type": "thinking", "thinking": "A warm hero first.", "signature": "sig-write"}
DONE = [{"type": "text", "text": "Done."}]


def unmarked(value):
	"""`value` without its cache markers, which may move between requests without missing the cache."""
	value = copy.deepcopy(value)
	for item in value if isinstance(value, list) else [value]:
		if isinstance(item, dict):
			item.pop("cache_control", None)
			for block in item.get("content") if isinstance(item.get("content"), list) else []:
				block.pop("cache_control", None)
	return value


def marked(body: dict) -> list[int]:
	"""The messages of a request that carry a cache marker."""
	return [
		i
		for i, message in enumerate(body["messages"])
		if isinstance(message["content"], list)
		and any("cache_control" in block for block in message["content"])
	]


def markers(body: dict) -> int:
	system = sum("cache_control" in block for block in body["system"])
	return system + len(marked(body)) + sum("cache_control" in tool for tool in body["tools"])


class TestTheAgentWritesThePage(IntegrationTestCase):
	def setUp(self):
		# the turn commits (AgentRunner.checkpoint); patched out so the test's rollback removes what it made
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		# an empty page, for which the turn's context brings the new-page skill generate_page needs
		self.page = make_page("Home", f"fw-{frappe.generate_hash(length=6)}", [])
		self.session_id = AISession.create({"home": page_home(self.page)}).name
		self.addCleanup(
			Path(frappe.get_site_path("private", "files", f"ai-generation-{self.page}.txt")).unlink,
			missing_ok=True,
		)

	def build(self, *replies: list[dict]) -> list[dict]:
		"""Run a turn that calls generate_page, the model's replies after that first one being `replies`;
		return the request bodies the API got."""
		runner = AgentRunner(
			"Build me a bakery page",
			OPUS,
			"k",
			workspace=PageWorkspace(page_home(self.page)),
			session_id=self.session_id,
		)
		with (
			ClaudeStandIn([PLAN, CALL], *replies) as api,
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		self.assertIn("Crumb", frappe.db.get_value("Builder Page", self.page, "draft_blocks"))
		return api.bodies

	def test_the_writer_repeats_the_round_s_request_and_adds_to_it(self):
		round_, writer, _ = self.build([WRITING, {"type": "text", "text": PAGE}], DONE)

		self.assertEqual(writer["tools"], round_["tools"])
		self.assertEqual(unmarked(writer["system"]), unmarked(round_["system"]))
		sent = len(round_["messages"])
		self.assertEqual(unmarked(writer["messages"][:sent]), unmarked(round_["messages"]))
		self.assertEqual(writer["messages"][sent], {"role": "assistant", "content": [PLAN, CALL]})
		for same in ("model", "thinking", "output_config"):
			self.assertEqual(writer.get(same), round_.get(same))
		self.assertNotIn("tool_choice", writer)
		# the cache entry the round wrote ends where its last marker is: marked again, it is read back
		self.assertIn(marked(round_)[-1], marked(writer))
		# and no entry is written past it, as no later request starts with the writer's own messages
		self.assertEqual(max(marked(writer)), marked(round_)[-1])
		self.assertLessEqual(markers(writer), 4)

	def test_the_writer_is_asked_for_the_page_in_place_of_the_tool_s_result(self):
		round_, writer, after = self.build([WRITING, {"type": "text", "text": PAGE}], DONE)

		[answer] = writer["messages"][len(round_["messages"]) + 1 :]
		result, ask = answer["content"][0], answer["content"][-1]
		self.assertEqual((result["type"], result["tool_use_id"]), ("tool_result", "toolu_build"))
		self.assertIn(WRITE_IT, str(result["content"]))
		self.assertIn(Prompts.GENERATION[:200], ask["text"])
		self.assertTrue(ask["text"].endswith(BUILD_IT))
		# the agent's next round gets generate_page's own result, not the writer's request
		results = [b for m in after["messages"] for b in m["content"] if b.get("type") == "tool_result"]
		self.assertIn("Page generated and saved", str(results[-1]["content"]))
		self.assertNotIn(BUILD_IT, str(after["messages"]))

	def test_a_writer_that_calls_a_tool_instead_hands_the_page_to_a_fresh_one(self):
		peek = {"type": "tool_use", "id": "toolu_read", "name": "read_page", "input": {}}
		_, _, fresh, _ = self.build([peek], [{"type": "text", "text": PAGE}], DONE)

		self.assertNotIn("tools", fresh)
		self.assertIn(Prompts.GENERATION[:200], fresh["system"][0]["text"])

	def test_a_request_the_api_turns_down_hands_the_page_to_a_fresh_writer(self):
		# litellm tries a call that fails twice over (num_retries=1)
		_, writer, again, fresh, _ = self.build(400, 400, [{"type": "text", "text": PAGE}], DONE)

		self.assertEqual(again, writer)
		self.assertNotIn("tools", fresh)
