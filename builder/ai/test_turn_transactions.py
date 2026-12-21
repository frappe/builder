import json
from functools import partial
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm, locks, page_writer
from builder.ai.agent import loop
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.page_writer import load_page_root
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import ScriptedModel, chunk, heading, make_page, texts

EDIT = [("edit_page", {"ops": '@txhead "Hello"'})]
BUILD = [("generate_page", {"brief": "A page for a bakery"})]
PREVIEW = "/files/written-elsewhere.webp"


class TestTurnTransactions(IntegrationTestCase):
	"""A turn's job reads the page, then holds its transaction open while the model streams. Frappe
	runs Postgres at REPEATABLE READ, so when another request commits a change to the page meanwhile
	(the preview job, the editor's autosave), the job can't write the page on its old snapshot; nor
	can it on MariaDB with innodb_snapshot_isolation, on by default from 11.6.2. On Postgres the
	failed query aborts the transaction: every later query fails until a rollback.

	The turn commits, and the other request works on a connection of its own, so what these tests
	make is committed, and deleted again in tearDown."""

	def setUp(self):
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"tx-home-{tag}", [heading("txhead", "Welcome")])
		self.session_id = AISession.create().name
		frappe.db.commit()
		# a page build keeps its raw output there
		self.addCleanup(
			Path(frappe.get_site_path("private", "files", f"ai-generation-{self.page}.txt")).unlink,
			missing_ok=True,
		)
		self.events: list[tuple[str, dict, bool]] = []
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

	def while_the_page_changes(self, stream):
		"""`stream`, whose first call streams while another request writes the page."""
		calls = []

		def stream_while_the_page_changes(*args, **kwargs):
			if not calls:
				self.write_the_page_elsewhere()
			calls.append(1)
			return stream(*args, **kwargs)

		return stream_while_the_page_changes

	def failing_once(self, write):
		"""`write`, whose first call fails on a query, as a save on an old snapshot does. Any failed
		query aborts a Postgres transaction; this one fails on every database."""
		calls = []

		def write_that_fails_once(page_id: str, *args):
			if not calls:
				calls.append(page_id)
				frappe.db.sql("update `tabBuilder Page` set no_such_column = 1 where name = %s", page_id)
			return write(page_id, *args)

		return write_that_fails_once

	def build(self, *args, **kwargs):
		"""The page generation's stream."""
		return iter([chunk(content='section\n  h1 "Crumb"\n', finish_reason="stop")])

	def turn(self, model, generation=None, log_error=None) -> AgentRunner:
		runner = AgentRunner(
			"go",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(self.page))),
			session_id=self.session_id,
		)
		# generate_page asks for the skill, which context gives an empty page only
		runner.attached_skills.add("new-page")
		with (
			patch.object(llm, "complete_with_tools", model),
			patch.object(llm, "complete", generation or self.build),
			patch("frappe.publish_realtime", self.record_event),
			patch.object(loop.logger, "error", lambda message, *args, **kwargs: self.logged.append(message)),
			# an Error Log commits on a connection of its own, and would outlive the test
			patch("frappe.log_error", side_effect=log_error),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
			# as the job does once the turn returns
			frappe.db.commit()
		return runner

	def record_event(self, event: str, message: dict | None = None, after_commit: bool = False, **kwargs):
		"""What the chat and the canvas get: an after_commit event only if its transaction commits."""
		sent = (event, message or {}, after_commit)
		if after_commit:
			frappe.db.after_commit.add(partial(self.events.append, sent))
		else:
			self.events.append(sent)

	def error_events(self) -> list[bool]:
		"""Whether each error event the chat got waited for a commit."""
		return [after_commit for event, _, after_commit in self.events if event.startswith("ai_chat_error")]

	def canvas_batches(self) -> list[list[dict]]:
		return [message["operations"] for event, message, _ in self.events if "tool_batch" in event]

	def last_message(self) -> dict:
		return AISession.get(self.session_id).get_messages()[-1]

	def assert_turn_let_go(self):
		self.assertFalse(AISession.is_session_running(self.session_id))
		token = locks.acquire(locks.page_key(self.page), 30)
		self.assertIsNotNone(token)
		locks.release(locks.page_key(self.page), token)

	def test_an_edit_lands_on_a_page_written_elsewhere_while_the_model_streamed(self):
		self.turn(self.while_the_page_changes(ScriptedModel(EDIT, "Done.")))

		# saved on the snapshot from before the stream, the edit would fail: could not serialize access
		self.assertEqual(texts(self.page)["txhead"], "Hello")
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "preview"), PREVIEW)
		self.assertEqual(self.last_message()["metadata"]["status"], "complete")
		self.assert_turn_let_go()

	def test_a_page_built_while_the_page_was_written_elsewhere_is_saved(self):
		self.turn(ScriptedModel(BUILD, "Done."), generation=self.while_the_page_changes(self.build))

		self.assertEqual(self.logged, [])
		self.assertIn("Crumb", frappe.db.get_value("Builder Page", self.page, "draft_blocks"))
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "preview"), PREVIEW)
		self.assertEqual(self.last_message()["metadata"]["status"], "complete")
		self.assert_turn_let_go()

	def test_a_build_whose_save_fails_ends_the_turn_in_the_chat(self):
		with patch.object(page_writer, "persist_page", self.failing_once(page_writer.persist_page)):
			self.turn(ScriptedModel(BUILD, "Done."))

		[logged] = self.logged
		self.assertIn("no_such_column", logged)
		self.assertEqual(self.last_message()["metadata"]["status"], "error")
		self.assertEqual(self.error_events(), [True])
		self.assert_turn_let_go()
		self.assertEqual(texts(self.page)["txhead"], "Welcome")

	def test_an_error_that_cannot_be_saved_still_reaches_the_chat(self):
		unsaved = frappe.QueryDeadlockError("could not serialize access due to concurrent update")
		with patch.object(AISession, "try_append_message", side_effect=unsaved):
			self.turn(ScriptedModel(RuntimeError("model down")))

		# sent at once: no commit is coming to send it
		self.assertEqual(self.error_events(), [False])
		self.assert_turn_let_go()

	def test_a_turn_that_lost_its_database_connection_still_ends_in_the_chat(self):
		def model_while_the_database_restarts(*args, **kwargs):
			# every later query raises, the rollback's too
			frappe.db._conn.close()
			raise RuntimeError("model down")

		gone = (frappe.db.OperationalError, frappe.db.InterfaceError)
		# the job's own commit fails too, once the turn has ended
		try:
			with self.assertRaises(gone):
				self.turn(model_while_the_database_restarts, log_error=frappe.db.OperationalError("gone"))
		finally:
			# whatever failed, tearDown and the next tests need a connection
			frappe.db.connect()

		self.assertEqual(self.error_events(), [False])
		# each line goes on with its traceback, with the site key taken out (redacted_traceback)
		self.assertEqual(
			[line.split(":")[0] for line in self.logged[1:]],
			[
				"Rollback failed",
				"Could not write the Error Log",
				"Could not save the turn's error message",
				"Rollback failed",
			],
		)
		self.assert_turn_let_go()

	def test_a_revert_snapshot_that_cannot_be_saved_is_tried_once(self):
		model = ScriptedModel(EDIT, [("edit_page", {"ops": "@txhead {color:red}"})], "Done.")
		with patch("builder.ai.agent.page.working_page.save_revert_snapshot", return_value=None) as save:
			self.turn(model)

		self.assertEqual(save.call_count, 1)
		self.assertNotIn("revertSnapshots", self.last_message()["metadata"])

	def test_a_reply_offers_no_revert_to_a_snapshot_a_failed_edit_took_back(self):
		with patch.object(page_writer, "save_draft_blocks", self.failing_once(page_writer.save_draft_blocks)):
			self.turn(ScriptedModel(EDIT, "Done."))

		# the edit's snapshot went with the savepoint of the tool that failed
		self.assertFalse(frappe.db.exists("Builder Snapshot", {"reference_name": self.page}))
		reply = self.last_message()["metadata"]
		self.assertEqual(reply["status"], "complete")
		self.assertNotIn("revertSnapshots", reply)

	def test_an_edit_whose_save_failed_is_neither_saved_later_nor_shown(self):
		model = ScriptedModel(EDIT, [("edit_page", {"ops": "@txhead {color:red}"})], "Done.")
		with patch.object(page_writer, "save_draft_blocks", self.failing_once(page_writer.save_draft_blocks)):
			self.turn(model)

		failed, applied = [message["content"] for message in model.messages if message["role"] == "tool"]
		self.assertTrue(failed.startswith("FAILED: edit_page errored"))
		self.assertNotIn("FAILED", applied)
		# the model was told the first edit failed: the second edit's save doesn't carry it, and
		# the canvas only gets the second
		self.assertEqual(texts(self.page)["txhead"], "Welcome")
		self.assertEqual(load_page_root(self.page)["children"][0]["baseStyles"]["color"], "red")
		[batch] = self.canvas_batches()
		self.assertNotIn("Hello", json.dumps(batch))
		# the failed edit's snapshot went with its savepoint: the second edit took it again
		snapshot = self.last_message()["metadata"]["revertSnapshots"][self.page]
		self.assertIn("Welcome", frappe.db.get_value("Builder Snapshot", snapshot, "data"))
