from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai import llm
from builder.ai.agent.events import TurnEvents
from builder.ai.agent.loop import AgentRunner, CancelledError
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import build_default_registry
from builder.ai.api import get_ai_session
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import ScriptedModel, heading, make_page


class TestTurnEvents(UnitTestCase):
	def setUp(self):
		self.sent = []

	def record(self):
		return patch("frappe.publish_realtime", lambda event, message, **kw: self.sent.append(message))

	def test_every_event_carries_the_workspace_tags(self):
		tags = {"page_id": "page-open", "build_page": {"page_id": "page-built"}}
		events = TurnEvents("Administrator", None, tags)
		with self.record():
			events.emit("progress", message="Building")

		self.assertEqual(self.sent[0]["build_page"]["page_id"], "page-built")
		self.assertEqual(self.sent[0]["page_id"], "page-open")

	def test_a_turn_on_the_open_page_names_no_page(self):
		workspace = PageWorkspace(ScreenContext(page_home("page-open")))
		events = TurnEvents("Administrator", None, workspace.event_tags)
		with self.record():
			events.emit("progress", message="Thinking")

		self.assertNotIn("build_page", self.sent[0])
		self.assertEqual(self.sent[0]["page_id"], "page-open")

	def test_chat_events_have_no_channel_and_canvas_events_go_to_their_page(self):
		events = TurnEvents("Administrator", "session-1")
		with patch("frappe.publish_realtime") as publish:
			events.emit("progress", message="Thinking")
			events.emit("tool_batch", channel=page_home("page-x"), operations=[])

		(chat, message), (canvas, _) = (call.args for call in publish.call_args_list)
		self.assertEqual((chat, canvas), ("ai_chat_progress", "ai_chat_tool_batch_page:page-x"))
		self.assertEqual(message["session_id"], "session-1")

	def test_a_handler_reports_what_its_call_did(self):
		events = TurnEvents("Administrator", None)
		with self.record():
			entry = events.begin_activity("search_images", "Searching for photos", "Searched for photos")
			events.set_done_summary("Found 12 photos")
			events.end_activity(entry)

		self.assertEqual([m["summary"] for m in self.sent], ["Searching for photos", "Found 12 photos"])

	def test_a_stopped_turn_leaves_no_step_running(self):
		events = TurnEvents("Administrator", None)
		with self.record():
			events.begin_activity("run_python", "Looking up site data", "Looked up site data")
			events.finish_running_steps()

		# cut off, not finished: it keeps the line it had while running
		self.assertEqual(events.timeline[0]["status"], "done")
		self.assertEqual(events.timeline[0]["summary"], "Looking up site data")

	def test_a_retry_takes_the_streamed_text_off_the_screen(self):
		events = TurnEvents("Administrator", None)
		with self.record():
			events.clear_text()
			events.stream_text("Half an ans")
			events.clear_text()

		streamed = [(m["chunk"], m.get("replace")) for m in self.sent]
		self.assertEqual(streamed, [("Half an ans", None), ("", True)])
		self.assertEqual(events.raw_text, "")


class TestTurnEventsInATurn(IntegrationTestCase):
	def setUp(self):
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		# and a failed round's rollback, which with no commits would take this test's page and chat
		rollback = patch.object(frappe.db, "rollback")
		rollback.start()
		self.addCleanup(rollback.stop)
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"te-home-{tag}", [heading("tehead1", "Welcome")])
		self.session_id = AISession.create().name

	def runner(self) -> AgentRunner:
		return AgentRunner(
			"read it",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(self.page))),
			session_id=self.session_id,
		)

	def turn(self, *rounds) -> AgentRunner:
		runner = self.runner()
		with (
			patch.object(llm, "complete_with_tools", ScriptedModel(*rounds)),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return runner

	def saved_steps(self) -> list[dict]:
		return AISession.get(self.session_id).get_messages()[-1]["metadata"].get("steps", [])

	def test_a_read_step_names_the_block_it_read(self):
		runner = self.turn([("read_page", {"ref": "@tehead1"})], "Done.")

		self.assertEqual(runner.events.tool_steps[0]["summary"], "Read block: <h1>")

	def test_a_stopped_turn_keeps_its_steps(self):
		self.turn([("read_page", {"ref": "@tehead1"})], CancelledError())

		self.assertEqual([s.get("summary") for s in self.saved_steps()], ["Read block: <h1>"])

	def test_a_failed_turn_keeps_its_steps(self):
		self.turn([("read_page", {"ref": "@tehead1"})], RuntimeError("model down"))

		self.assertEqual([s.get("summary") for s in self.saved_steps()], ["Read block: <h1>"])

	def test_a_chat_that_reloads_mid_turn_gets_the_steps_so_far(self):
		model = ScriptedModel([("read_page", {"ref": "@tehead1"})], "Done.")
		seen = []

		def complete(*args, **kwargs):
			# the second model call comes after the read step: the user reloads here
			if model.rounds == ["Done."]:
				seen.append(get_ai_session(session_id=self.session_id))
			return model(*args, **kwargs)

		runner = self.runner()
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		self.assertTrue(seen[0]["is_running"])
		self.assertEqual([s.get("summary") for s in seen[0]["live_turn"]["steps"]], ["Read block: <h1>"])
		self.assertEqual(get_ai_session(session_id=self.session_id)["live_turn"], {})
		self.assertEqual(AISession.live_turn(self.session_id), {})


class TestLiveTurn(UnitTestCase):
	"""What a chat that reloads mid-turn reads: saved at most every LIVE_SAVE_SECONDS."""

	def setUp(self):
		self.session_id = frappe.generate_hash(length=10)
		self.addCleanup(frappe.cache.delete_value, AISession.live_turn_key(self.session_id))
		self.now = 100.0
		clock = patch("builder.ai.agent.events.time.monotonic", lambda: self.now)
		clock.start()
		self.addCleanup(clock.stop)
		self.sent = []
		publish = patch("frappe.publish_realtime", lambda event, message, **kw: self.sent.append(message))
		publish.start()
		self.addCleanup(publish.stop)
		self.events = TurnEvents("Administrator", self.session_id)

	def saved(self) -> dict:
		return AISession.live_turn(self.session_id)

	def test_streamed_text_is_saved_at_most_twice_a_second(self):
		self.events.stream_text("I updated")
		self.assertEqual(self.saved()["text"], "I updated")

		self.now += 0.2
		self.events.stream_text(" the hero")
		self.assertEqual(self.saved()["text"], "I updated")

		self.now += 0.4
		self.events.stream_text(" heading")
		self.assertEqual(self.saved()["text"], "I updated the hero heading")

	def test_a_save_sends_the_whole_text_to_fill_a_reloaded_chat(self):
		self.events.stream_text("I updated")
		self.now += 0.2
		self.events.stream_text(" the hero")
		self.now += 0.4
		self.events.stream_text(" heading")

		streamed = [(m["chunk"], m.get("replace")) for m in self.sent]
		self.assertEqual(
			streamed,
			[("I updated", True), (" the hero", None), ("I updated the hero heading", True)],
		)

	def test_a_rounds_narration_replaces_its_streamed_text(self):
		self.events.stream_text("Reading the page first")
		self.events.add_narration("Reading the page first")

		self.assertEqual(self.saved()["text"], "")
		self.assertEqual([s["text"] for s in self.saved()["steps"]], ["Reading the page first"])

	def test_reasoning_so_far_is_saved_on_its_thinking_step(self):
		thinking = self.events.add_step("thinking", status="running")
		self.now += 0.2
		self.events.stream_reasoning(thinking, "Look at")
		self.assertEqual(self.saved()["steps"], [])

		self.now += 0.4
		self.events.stream_reasoning(thinking, " the hero")
		self.assertEqual([s["text"] for s in self.saved()["steps"]], ["Look at the hero"])
		self.assertEqual(self.sent[-1]["text"], "Look at the hero")


class TestStepLabels(IntegrationTestCase):
	def test_every_tool_the_loop_runs_as_a_step_has_a_line_in_the_users_words(self):
		registry = build_default_registry()
		as_steps = [registry.get(name) for name in registry.names()]
		as_steps = [t for t in as_steps if t.side == "server"]

		unnamed = [t.name for t in as_steps if not (t.label or t.describe)]
		self.assertEqual(unnamed, [])

	def test_a_page_read_names_the_page_however_the_model_named_it(self):
		tag = frappe.generate_hash(length=6)
		open_page = make_page("Landing", f"sl-landing-{tag}", [])
		other = make_page("Contact", f"sl-contact-{tag}", [])
		ctx = SimpleNamespace(workspace=SimpleNamespace(page_id=open_page))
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
