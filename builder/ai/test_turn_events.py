from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import llm
from builder.ai.agent.events import TurnEvents
from builder.ai.agent.loop import SCRIPT_TWIN_TOOLS, AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import build_default_registry
from builder.ai.session import AISession
from builder.ai.test_page_changes import ScriptedModel, heading, make_page


class TestTurnEvents(FrappeTestCase):
	def setUp(self):
		self.sent = []

	def record(self):
		return patch("frappe.publish_realtime", lambda event, message, **kw: self.sent.append(message))

	def test_every_event_carries_the_workspace_tags(self):
		tags = {"page_id": "page-open", "build_page": {"page_id": "page-built"}}
		events = TurnEvents("Administrator", None, "page-open", tags)
		with self.record():
			events.emit("progress", message="Building")

		self.assertEqual(self.sent[0]["build_page"]["page_id"], "page-built")
		self.assertEqual(self.sent[0]["page_id"], "page-open")

	def test_a_turn_on_the_open_page_names_no_page(self):
		workspace = PageWorkspace("page-open")
		events = TurnEvents("Administrator", None, workspace.channel, workspace.event_tags)
		with self.record():
			events.emit("progress", message="Thinking")

		self.assertNotIn("build_page", self.sent[0])
		self.assertEqual(self.sent[0]["page_id"], "page-open")

	def test_a_chat_with_no_page_uses_the_session_channel(self):
		events = TurnEvents("Administrator", "session-1", None)
		with patch("frappe.publish_realtime") as publish:
			events.emit("progress", message="Thinking")

		event, message = publish.call_args.args
		self.assertEqual(event, "ai_chat_progress_session-1")
		self.assertNotIn("page_id", message)

	def test_a_handler_reports_what_its_call_did(self):
		events = TurnEvents("Administrator", None, "page-open")
		with self.record():
			entry = events.begin_activity("search_images", "Searching for photos", "Searched for photos")
			events.set_done_summary("Found 12 photos")
			events.end_activity(entry)

		self.assertEqual([m["summary"] for m in self.sent], ["Searching for photos", "Found 12 photos"])

	def test_a_retry_takes_the_streamed_text_off_the_screen(self):
		events = TurnEvents("Administrator", None, "page-open", None)
		with self.record():
			events.clear_text()
			events.stream_text("Half an ans")
			events.clear_text()

		streamed = [(m["chunk"], m.get("replace")) for m in self.sent]
		self.assertEqual(streamed, [("Half an ans", None), ("", True)])
		self.assertEqual(events.live_text, "")


class TestTurnEventsInATurn(FrappeTestCase):
	def test_a_read_step_names_the_block_it_read(self):
		tag = frappe.generate_hash(length=6)
		page = make_page("Home", f"te-home-{tag}", [heading("tehead1", "Welcome")])
		session_id = AISession.create({"page": page}).name
		runner = AgentRunner("read it", "m", "k", workspace=PageWorkspace(page), session_id=session_id)
		with (
			patch.object(
				llm, "complete_with_tools", ScriptedModel([("read_page", {"ref": "@tehead1"})], "Done.")
			),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		self.assertEqual(runner.events.tool_steps[0]["summary"], "Read block: <h1>")


class TestStepLabels(FrappeTestCase):
	def test_every_tool_the_loop_runs_as_a_step_has_a_line_in_the_users_words(self):
		registry = build_default_registry()
		as_steps = [registry.get(name) for name in registry.names()]
		as_steps = [t for t in as_steps if t.side == "server" or t.name in SCRIPT_TWIN_TOOLS]

		unnamed = [t.name for t in as_steps if not (t.label or t.describe)]
		self.assertEqual(unnamed, [])

	def test_a_page_read_names_the_page_however_the_model_named_it(self):
		tag = frappe.generate_hash(length=6)
		open_page = make_page("Landing", f"sl-landing-{tag}", [])
		other = make_page("Contact", f"sl-contact-{tag}", [])
		ctx = SimpleNamespace(page_id=open_page, workspace=None)
		read_page = build_default_registry().get("read_page")

		lines = {
			repr(args): read_page.step_labels(ctx, args)[1]
			for args in [
				{},
				{"page_id": open_page},
				{"page_id": other},
				{"page_id": f"sl-contact-{tag}"},
				{"page_id": "Contact"},
			]
		}

		self.assertEqual(
			list(lines.values()),
			[
				"Read the page",
				"Read the page",
				"Read page: Contact",
				"Read page: Contact",
				"Read page: Contact",
			],
			lines,
		)
