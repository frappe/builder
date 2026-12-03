from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import llm, locks
from builder.ai.agent.loop import AgentRunner
from builder.ai.session import AISession
from builder.ai.test_page_changes import ScriptedModel, heading, make_page, texts

LOCKED = "Another AI request is still working on this page"


class TestPageWorkspace(FrappeTestCase):
	def setUp(self):
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"pc-home-{tag}", [heading("pchead", "Welcome")])
		self.session_id = AISession.create({"page": self.page}).name
		self.model_calls = 0

	def turn(self, *rounds) -> AgentRunner:
		model = ScriptedModel(*rounds)

		def complete(*args, **kwargs):
			self.model_calls += 1
			return model()

		runner = AgentRunner("go", "m", "k", page_id=self.page, session_id=self.session_id)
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
		return AISession.get(self.session_id).get_messages()[-1]["content"]

	def test_an_edit_lands_on_the_page_and_the_lock_is_freed(self):
		runner = self.turn([("edit_page", {"ops": '@pchead "Hello"'})], "Done.")

		self.assertEqual(texts(self.page)["pchead"], "Hello")
		self.assertTrue(runner.workspace.revert_snapshot)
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
			AgentRunner("go", "m", "k", page_id=self.page, session_id=self.session_id).run()

		self.assert_page_is_free()
