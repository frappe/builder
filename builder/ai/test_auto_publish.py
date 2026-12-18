import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import auto_publish, llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import ScriptedModel, heading, make_page
from builder.builder.doctype.builder_page.builder_page import BuilderPage


def live_text(page_id: str) -> str | None:
	blocks = frappe.db.get_value("Builder Page", page_id, "blocks")
	root = (json.loads(blocks) or [None])[0] if blocks else None
	return root["children"][0]["innerHTML"] if root else None


def draft_text(page_id: str) -> str | None:
	blocks = frappe.db.get_value("Builder Page", page_id, "draft_blocks")
	return json.loads(blocks)[0]["children"][0]["innerHTML"] if blocks else None


class TestAutoPublish(IntegrationTestCase):
	"""A turn commits every round; the commit is patched out so the class rollback removes what turns write."""

	def setUp(self):
		for patcher in (
			patch.object(frappe.db, "commit"),
			patch.object(BuilderPage, "enqueue_preview_image"),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		self.addCleanup(auto_publish.set_on, False)
		tag = frappe.generate_hash(length=6)
		self.page = make_page("Home", f"ap-home-{tag}", [heading("aphead", "Welcome")])
		self.session_id = AISession.create({"home": page_home(self.page)}).name
		self.events: list[tuple[str, dict]] = []
		self.sent: list[str] = []

	def turn(self, *rounds) -> dict:
		"""Run a turn on the page and return its reply."""
		model = ScriptedModel(*rounds)

		def complete(model_id, messages, *args, **kwargs):
			self.sent.extend(str(m.get("content")) for m in messages)
			return model()

		runner = AgentRunner(
			"go", "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)
		record = lambda event, message, **kwargs: self.events.append((event, message))  # noqa: E731
		with (
			patch.object(llm, "complete_with_tools", complete),
			patch("frappe.publish_realtime", record),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return self.messages()[-1]

	def messages(self) -> list[dict]:
		return AISession.get(self.session_id).get_messages()

	def edit(self, text: str = "Hello") -> dict:
		return self.turn([("edit_page", {"ops": f'@aphead "{text}"'})], "Done.")

	def test_with_it_off_an_edit_stays_a_draft(self):
		reply = self.edit()

		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "published"), 0)
		self.assertEqual(draft_text(self.page), "Hello")
		self.assertNotIn("autoPublished", reply["metadata"])
		self.assertFalse(any("auto-publish" in text for text in self.sent))

	def test_a_finished_edit_goes_live(self):
		auto_publish.set_on(True)

		reply = self.edit()

		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "published"), 1)
		self.assertEqual(live_text(self.page), "Hello")
		self.assertEqual(reply["metadata"]["autoPublished"], "live")
		self.assertIn("revertSnapshot", reply["metadata"])
		refetches = [m for e, m in self.events if e.endswith("_refetch") or "refetch" in e]
		self.assertIn(["page"], [m.get("resources") for m in refetches])
		self.assertTrue(any("auto-publish is on" in text and "go live" in text for text in self.sent))

	def test_a_page_taken_offline_stays_a_draft(self):
		frappe.db.set_value("Builder Page", self.page, "published_at", frappe.utils.now())
		auto_publish.set_on(True)

		reply = self.edit()

		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "published"), 0)
		self.assertNotIn("autoPublished", reply["metadata"])
		self.assertTrue(any("taken offline" in text for text in self.sent))

	def test_a_failed_publish_keeps_the_edit_and_says_so(self):
		auto_publish.set_on(True)

		with patch.object(BuilderPage, "publish", side_effect=frappe.ValidationError("Plan limit reached")):
			reply = self.edit()

		self.assertEqual(draft_text(self.page), "Hello")
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "published"), 0)
		self.assertIn("publishing it failed (Plan limit reached)", reply["content"])
		self.assertNotIn("autoPublished", reply["metadata"])

	def test_reverting_an_auto_published_turn_takes_the_live_page_back(self):
		auto_publish.set_on(True)
		snapshot = self.edit()["metadata"]["revertSnapshot"]

		frappe.get_doc("Builder Page", self.page).restore_snapshot(snapshot, live=True)

		self.assertEqual(live_text(self.page), "Welcome")
		self.assertEqual(frappe.db.get_value("Builder Page", self.page, "published"), 1)
