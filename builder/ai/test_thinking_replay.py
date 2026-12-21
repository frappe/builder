"""Within a turn, Claude's signed thinking goes back to it each round, ahead of its calls and unchanged, on
Anthropic's own API only. On Opus 5.5 that thinking also holds the notes it keeps between tool calls."""

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.session import AISession, page_home
from builder.ai.test_anthropic_route import OPUS
from builder.ai.test_page_changes import chunk, heading, make_page, tool_call

PLAN = {"type": "thinking", "thinking": "Change the heading.", "signature": "sig-plan"}
HIDDEN = {"type": "redacted_thinking", "data": "encrypted-thought"}
NOTE = {"type": "thinking", "thinking": "Now the second call.", "signature": "sig-note"}
EDIT = {"ops": '@trhead "Hello"'}


def thought(*blocks, summary=None):
	"""A chunk carrying thinking as litellm streams it, on both of the places it puts it."""
	delta = SimpleNamespace(
		content=None,
		tool_calls=None,
		reasoning_content=summary,
		thinking_blocks=list(blocks),
		provider_specific_fields={"thinking_blocks": list(blocks)},
	)
	return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


class TestThinkingGoesBack(IntegrationTestCase):
	def setUp(self):
		# the turn commits (AgentRunner.checkpoint); patched out so the test's rollback removes what it made
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		self.page = make_page("Home", f"tr-{frappe.generate_hash(length=6)}", [heading("trhead", "Welcome")])
		self.session_id = AISession.create({"home": page_home(self.page)}).name

	def turn(self, first_round: list, on_anthropic=True) -> list[list[dict]]:
		"""Run a turn whose first round streams `first_round` and whose second says "Done."; return the
		messages each round was sent."""
		rounds = [first_round, [chunk(content="Done.", finish_reason="stop")]]
		sent = []

		def complete(model, messages, *args, **kwargs):
			sent.append(copy.deepcopy(messages))
			return iter(rounds.pop(0))

		runner = AgentRunner(
			"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch.object(llm, "on_anthropic_api", return_value=on_anthropic),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return sent

	def replied(self, sent) -> dict:
		[reply] = [m for m in sent[1] if m["role"] == "assistant" and m.get("tool_calls")]
		return reply

	def test_the_next_round_gets_the_signed_thinking_back(self):
		sent = self.turn(
			[
				thought({"type": "thinking", "thinking": "Change "}, summary="Change "),
				thought({"type": "thinking", "thinking": "the heading."}, summary="the heading."),
				thought(PLAN, summary=""),
				thought(HIDDEN),
				chunk(tool_calls=[tool_call("edit_page", EDIT)], finish_reason="tool_calls"),
			]
		)

		self.assertEqual(self.replied(sent)["thinking_blocks"], [PLAN, HIDDEN])

	def test_thinking_written_after_the_first_call_is_left_out(self):
		# litellm sends thinking back ahead of every call, so this block would come back out of place
		sent = self.turn(
			[
				thought(PLAN),
				chunk(tool_calls=[tool_call("edit_page", EDIT)]),
				thought(NOTE),
				chunk(tool_calls=[tool_call("read_page", {}, 1)], finish_reason="tool_calls"),
			]
		)

		self.assertEqual(self.replied(sent)["thinking_blocks"], [PLAN])

	def test_other_routes_send_no_thinking_back(self):
		sent = self.turn(
			[thought(PLAN), chunk(tool_calls=[tool_call("edit_page", EDIT)], finish_reason="tool_calls")],
			on_anthropic=False,
		)

		self.assertNotIn("thinking_blocks", self.replied(sent))


class ClaudeStandIn:
	"""A local stand-in for api.anthropic.com that streams scripted replies as Anthropic's API does, and
	records the request bodies litellm sends it. A reply that is a status code is an error of that status."""

	def __init__(self, *replies: list[dict]):
		self.replies = list(replies)

	def __enter__(self):
		self.bodies = []
		stand_in = self

		class Handler(BaseHTTPRequestHandler):
			def do_POST(self):
				stand_in.bodies.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
				reply = stand_in.replies.pop(0)
				status, kind, data = (
					(reply, "application/json", turned_down())
					if isinstance(reply, int)
					else (200, "text/event-stream", server_sent(reply))
				)
				self.send_response(status)
				self.send_header("content-type", kind)
				self.send_header("content-length", str(len(data)))
				self.end_headers()
				self.wfile.write(data)

			def log_message(self, *args):
				pass

		self.server = HTTPServer(("127.0.0.1", 0), Handler)
		threading.Thread(target=self.server.serve_forever, daemon=True).start()
		self.route = patch(
			"builder.ai.llm.route",
			return_value=(OPUS, {"api_base": f"http://127.0.0.1:{self.server.server_port}"}, "test-key"),
		)
		self.route.start()
		return self

	def __exit__(self, *exc):
		self.route.stop()
		self.server.shutdown()
		self.server.server_close()


def turned_down() -> bytes:
	error = {"type": "invalid_request_error", "message": "messages.1.content.0: invalid signature"}
	return json.dumps({"type": "error", "error": error}).encode()


def server_sent(content: list[dict]) -> bytes:
	"""A reply of these content blocks as the event stream Anthropic's Messages API sends."""
	calls = any(block["type"] == "tool_use" for block in content)
	start = {
		"id": "msg_test",
		"type": "message",
		"role": "assistant",
		"model": "claude-opus-5-5",
		"content": [],
	}
	events = [
		{"type": "message_start", "message": {**start, "usage": {"input_tokens": 9, "output_tokens": 1}}}
	]
	for index, block in enumerate(content):
		events.extend({**event, "index": index} for event in block_events(block))
	stop = "tool_use" if calls else "end_turn"
	events.append({"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 9}})
	events.append({"type": "message_stop"})
	return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def block_events(block: dict) -> list[dict]:
	kind = block["type"]
	if kind == "thinking":
		return [
			{
				"type": "content_block_start",
				"content_block": {"type": "thinking", "thinking": "", "signature": ""},
			},
			{
				"type": "content_block_delta",
				"delta": {"type": "thinking_delta", "thinking": block["thinking"]},
			},
			{
				"type": "content_block_delta",
				"delta": {"type": "signature_delta", "signature": block["signature"]},
			},
			{"type": "content_block_stop"},
		]
	if kind == "tool_use":
		arguments = json.dumps(block["input"])
		return [
			{"type": "content_block_start", "content_block": {**block, "input": {}}},
			{"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": arguments}},
			{"type": "content_block_stop"},
		]
	if kind == "text":
		return [
			{"type": "content_block_start", "content_block": {"type": "text", "text": ""}},
			{"type": "content_block_delta", "delta": {"type": "text_delta", "text": block["text"]}},
			{"type": "content_block_stop"},
		]
	return [{"type": "content_block_start", "content_block": block}, {"type": "content_block_stop"}]


class TestWhatGoesBackOnTheWire(IntegrationTestCase):
	"""The same, through the litellm Builder runs: it streams the blocks the loop keeps, and sends them
	back as Anthropic wants them, ahead of the tool call they led to."""

	def setUp(self):
		TestThinkingGoesBack.setUp(self)

	def test_the_second_request_carries_the_first_reply_s_thinking_before_its_call(self):
		call = {"type": "tool_use", "id": "toolu_edit", "name": "edit_page", "input": EDIT}
		runner = AgentRunner(
			"go", OPUS, "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		with (
			ClaudeStandIn([PLAN, HIDDEN, call], [{"type": "text", "text": "Done."}]) as api,
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		[reply] = [m for m in api.bodies[1]["messages"] if m["role"] == "assistant"][-1:]
		self.assertEqual(reply["content"], [PLAN, HIDDEN, call])
		self.assertEqual(runner.stop_reason, "model_finished")

	def test_thinking_the_api_turns_down_is_dropped_and_the_round_asked_again(self):
		call = {"type": "tool_use", "id": "toolu_edit", "name": "edit_page", "input": EDIT}
		runner = AgentRunner(
			"go", OPUS, "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		# litellm tries a call that fails twice over (num_retries=1)
		with (
			ClaudeStandIn([PLAN, call], 400, 400, [{"type": "text", "text": "Done."}]) as api,
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		blocks = [
			block
			for message in api.bodies[-1]["messages"]
			if message["role"] == "assistant"
			for block in message["content"]
		]
		self.assertEqual([block for block in blocks if block["type"] == "tool_use"], [call])
		self.assertFalse({"thinking", "redacted_thinking"} & {block["type"] for block in blocks})
		self.assertEqual(len(api.bodies), 4)
		self.assertTrue(runner.thinking_rejected)
		self.assertEqual(runner.stop_reason, "model_finished")
