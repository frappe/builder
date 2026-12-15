from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm, locks
from builder.ai.agent.loop import AgentRunner, CancelledError
from builder.ai.agent.page.context import PageContext
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import ScriptedModel, heading, make_page, texts

LOCKED = "Another AI request is still working on this page"


class TestPageWorkspace(IntegrationTestCase):
	def setUp(self):
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		# and a failed round's rollback, which with no commits would take this test's page and chat
		rollback = patch.object(frappe.db, "rollback")
		rollback.start()
		self.addCleanup(rollback.stop)
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"pc-home-{tag}", [heading("pchead", "Welcome")])
		self.session_id = AISession.create({"home": page_home(self.page)}).name
		self.model_calls = 0

	def turn(self, *rounds) -> AgentRunner:
		model = ScriptedModel(*rounds)

		def complete(*args, **kwargs):
			self.model_calls += 1
			return model()

		runner = AgentRunner(
			"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return runner

	def assert_page_is_free(self):
		token = locks.acquire(locks.page_key(self.page), 30)
		self.assertIsNotNone(token)
		locks.release(locks.page_key(self.page), token)

	def last_reply(self) -> str:
		return self.last_message()["content"]

	def last_message(self) -> dict:
		return AISession.get(self.session_id).get_messages()[-1]

	def turn_that_edits_then(self, error: Exception) -> AgentRunner:
		"""A turn whose first round edits the page and whose second model call raises."""
		edit = ScriptedModel([("edit_page", {"ops": '@pchead "Hello"'})])
		calls = []

		def complete(*args, **kwargs):
			calls.append(1)
			if len(calls) > 1:
				raise error
			return edit()

		runner = AgentRunner(
			"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return runner

	def assert_reply_keeps_the_page(self, runner: AgentRunner, status: str):
		metadata = self.last_message()["metadata"]
		self.assertEqual(texts(self.page)["pchead"], "Hello")
		self.assertEqual(metadata["status"], status)
		self.assertEqual(metadata["pageMarks"], {self.page: runner.workspace.saved_mark})
		self.assertEqual(metadata["revertSnapshot"], runner.workspace.revert_snapshot)
		self.assertEqual(metadata["pageId"], self.page)

	def opened(self) -> AgentRunner:
		runner = AgentRunner(
			"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		runner.workspace.open(runner)
		self.addCleanup(runner.workspace.close, runner)
		return runner

	def test_an_edit_lands_on_the_page_and_the_lock_is_freed(self):
		runner = self.turn([("edit_page", {"ops": '@pchead "Hello"'})], "Done.")

		self.assertEqual(texts(self.page)["pchead"], "Hello")
		self.assertTrue(runner.workspace.revert_snapshot)
		self.assertEqual(
			{key: self.last_message()["metadata"].get(key) for key in ("revertSnapshot", "pageId")},
			{"revertSnapshot": runner.workspace.revert_snapshot, "pageId": self.page},
		)
		self.assert_page_is_free()

	def test_a_turn_on_a_page_another_turn_holds_does_not_start(self):
		key = locks.page_key(self.page)
		token = locks.acquire(key, 30)
		try:
			self.turn("Done.")
		finally:
			locks.release(key, token)

		self.assertEqual(self.model_calls, 0)
		self.assertIn(LOCKED, self.last_reply())

	def test_the_lock_is_freed_when_the_turn_fails(self):
		def fail(*args, **kwargs):
			raise RuntimeError("model down")

		with patch.object(llm, "complete_with_tools", fail), patch("frappe.publish_realtime"):
			AgentRunner(
				"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
			).run()

		self.assert_page_is_free()

	def test_a_failed_turn_that_changed_the_page_can_be_reverted(self):
		runner = self.turn_that_edits_then(RuntimeError("model down"))

		self.assert_reply_keeps_the_page(runner, "error")

	def test_a_stopped_turn_that_changed_the_page_can_be_reverted(self):
		runner = self.turn_that_edits_then(CancelledError())

		self.assert_reply_keeps_the_page(runner, "cancelled")

	def test_a_server_tool_that_changes_the_page_is_snapshotted_first(self):
		runner = self.opened()

		runner.workspace.before_tool(runner, runner.registry.get("read_page"))
		self.assertIsNone(runner.workspace.revert_snapshot)
		runner.workspace.before_tool(runner, runner.registry.get("set_page_script"))
		self.assertTrue(runner.workspace.revert_snapshot)

	def test_a_tree_a_tool_queued_lands_after_the_tool(self):
		runner = self.opened()
		root = {"blockId": "root", "element": "div", "children": [heading("pchead", "Queued")]}
		runner.workspace.queue_client_op({"tool_name": "set_page_blocks", "args": {"blocks": root}})

		with patch("frappe.publish_realtime"):
			applied = runner.workspace.after_tool(runner, "extract_component")

		self.assertEqual([op["tool_name"] for op in applied], ["set_page_blocks"])
		self.assertEqual(texts(self.page)["pchead"], "Queued")
		self.assertTrue(runner.workspace.revert_snapshot)
		self.assertEqual(runner.workspace.after_tool(runner, "extract_component"), [])

	def test_attached_blocks_go_under_the_prompt(self):
		runner = self.opened()
		page = PageContext(runner.workspace)
		self.assertEqual(page.user_prompt_addon(runner), "")

		runner.selected_block_ids = ["pchead"]
		self.assertIn("ATTACHED BLOCKS", page.user_prompt_addon(runner))
		self.assertIn("pchead (<h1>)", page.user_prompt_addon(runner))
