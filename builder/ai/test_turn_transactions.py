from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm, locks, page_writer
from builder.ai.agent import loop
from builder.ai.agent.artifact import generate_page_markup
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import ScriptedModel, chunk, heading, make_page, texts

EDIT = [("edit_page", {"ops": '@txhead "Hello"'})]
PREVIEW = "/files/written-elsewhere.webp"


class TestTurnTransactions(IntegrationTestCase):
	"""A turn's job reads the page, then holds its transaction open while the model streams. Frappe
	runs Postgres at REPEATABLE READ, so when another request commits a change to the page meanwhile
	(the preview job, the editor's autosave), the job can't write the page on its old snapshot.

	The other request needs a connection of its own and real commits, so what these tests make is
	committed, and deleted again in tearDown."""

	def setUp(self):
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"tx-home-{tag}", [heading("txhead", "Welcome")])
		self.session_id = AISession.create({"home": page_home(self.page)}).name
		frappe.db.commit()
		self.events: list[tuple[str, bool]] = []
		self.logged: list[str] = []

	def tearDown(self):
		frappe.db.rollback()
		frappe.db.delete(AISession.MESSAGE_DOCTYPE, {"session": self.session_id})
		frappe.db.delete(AISession.DOCTYPE, {"name": self.session_id})
		frappe.db.delete("Builder Snapshot", {"reference_name": self.page})
		frappe.db.delete("Builder Page", {"name": self.page})
		frappe.db.commit()

	def write_the_page_elsewhere(self):
		"""What the preview job does: write the page on a connection of its own, and commit. Not
		secondary_connection(), which leaves the test on the second connection after its first use."""
		job = frappe.local.db
		frappe.connect()
		try:
			page = frappe.get_doc("Builder Page", self.page)
			page.db_set("preview", PREVIEW, commit=True, update_modified=False)
		finally:
			frappe.local.db.close()
			frappe.local.db = job

	def model_while_the_page_changes(self, *rounds):
		"""The scripted model, whose first step streams while another request writes the page."""
		model = ScriptedModel(*rounds)

		def stream(*args, **kwargs):
			if len(model.rounds) == len(rounds):
				self.write_the_page_elsewhere()
			return model(*args, **kwargs)

		return stream

	def turn(self, model, log_error=None) -> AgentRunner:
		runner = AgentRunner(
			"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		with (
			patch.object(llm, "complete_with_tools", model),
			patch("frappe.publish_realtime", self.record_event),
			patch.object(loop.logger, "error", lambda message, *args, **kwargs: self.logged.append(message)),
			# an Error Log commits on a connection of its own, and would outlive the test
			patch("frappe.log_error", side_effect=log_error),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return runner

	def record_event(self, event: str, message: dict | None = None, **kwargs):
		self.events.append((event, kwargs.get("after_commit", False)))

	def error_events(self) -> list[bool]:
		"""Whether each error event the turn sent waited for a commit."""
		return [after_commit for event, after_commit in self.events if event.startswith("ai_chat_error")]

	def last_message(self) -> dict:
		return AISession.get(self.session_id).get_messages()[-1]

	def assert_turn_let_go(self):
		self.assertFalse(AISession.is_session_running(self.session_id))
		token = locks.acquire(locks.page_key(self.page), 30)
		self.assertIsNotNone(token)
		locks.release(locks.page_key(self.page), token)

	def test_an_edit_lands_on_a_page_written_elsewhere_while_the_model_streamed(self):
		self.turn(self.model_while_the_page_changes(EDIT, "Done."))

		# saved on the snapshot from before the stream, the edit fails: could not serialize access
		self.assertEqual(self.logged, [])
		self.assertEqual(texts(self.page)["txhead"], "Hello")
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "preview"), PREVIEW)
		self.assertEqual(self.last_message()["metadata"]["status"], "complete")
		self.assert_turn_let_go()

	def test_a_save_that_fails_mid_round_comes_back_to_the_model_and_the_next_round_lands_it(self):
		"""edit_page is a server tool: its save failing rolls back to the tool's savepoint and
		hands the model a FAILED result, and the commit after the next stream gives the retry a
		fresh snapshot"""
		save = page_writer.save_draft_blocks
		saves = []

		def save_after_a_write_elsewhere(page_id: str, root: dict):
			if not saves:
				# the round read the page before the other write landed: no fresh snapshot can help
				frappe.db.get_value("Builder Page", page_id, "modified")
				self.write_the_page_elsewhere()
			saves.append(page_id)
			save(page_id, root)

		model = ScriptedModel(EDIT, EDIT, "Done.")
		with patch.object(page_writer, "save_draft_blocks", save_after_a_write_elsewhere):
			self.turn(model)

		failed, landed = [m["content"] for m in model.messages if m.get("role") == "tool"]
		self.assertIn("could not serialize access", failed)
		self.assertFalse(landed.startswith("FAILED"), landed)
		self.assertEqual(self.logged, [])
		self.assertEqual(self.last_message()["metadata"]["status"], "complete")
		self.assert_turn_let_go()
		self.assertEqual(texts(self.page)["txhead"], "Hello")
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "preview"), PREVIEW)

	def test_an_error_that_cannot_be_saved_still_reaches_the_chat(self):
		unsaved = frappe.QueryDeadlockError("could not serialize access due to concurrent update")
		with patch.object(AISession, "try_append_message", side_effect=unsaved):
			self.turn(ScriptedModel(RuntimeError("model down")))

		# sent at once: no commit is coming to send it
		self.assertEqual(self.error_events(), [False])
		self.assert_turn_let_go()

	def test_a_turn_that_lost_its_database_connection_still_ends_in_the_chat(self):
		# Postgres restarted mid-turn: every query, the rollback too, raises
		gone = frappe.db.OperationalError("server closed the connection unexpectedly")
		with (
			patch.object(frappe.db, "rollback", side_effect=gone),
			patch.object(AISession, "try_append_message", side_effect=gone),
		):
			self.turn(ScriptedModel(RuntimeError("model down")), log_error=gone)

		self.assertEqual(self.error_events(), [False])
		self.assert_turn_let_go()

	def test_a_generated_page_is_saved_when_the_page_was_written_elsewhere_meanwhile(self):
		runner = AgentRunner(
			"build it", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		runner.workspace.open(runner)
		self.addCleanup(runner.workspace.close, runner)
		# the generator keeps its raw output there
		self.addCleanup(
			Path(frappe.get_site_path("private", "files", f"ai-generation-{self.page}.txt")).unlink,
			missing_ok=True,
		)

		def stream(*args, **kwargs):
			self.write_the_page_elsewhere()
			return iter([chunk(content='section\n  h1 "Crumb"\n', finish_reason="stop")])

		with patch.object(llm, "complete", stream), patch("frappe.publish_realtime"):
			generate_page_markup(runner, {"brief": "A page for a bakery"}, {"id": 0, "kind": "tool"})

		self.assertIn("Crumb", frappe.db.get_value("Builder Page", self.page, "draft_blocks"))
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "preview"), PREVIEW)
