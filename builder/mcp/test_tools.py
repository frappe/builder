"""Builder's MCP tools (builder.mcp.tools) on this site: they read and write pages as the editor and Bob do, and
answer every refusal with a message the agent can act on."""

from unittest.mock import patch

import frappe
from frappe import _
from frappe.tests import IntegrationTestCase

from builder.ai import locks
from builder.ai.page_writer import load_page_root
from builder.ai.test_page_changes import heading, make_page
from builder.mcp import tools
from builder.mcp.tools import ToolError, call, outcome
from builder.mcp.tools.pages import HOLD_SECONDS

PAGE = """div {display:flex;flex-direction:column;width:100%} // body
  section {padding:64px 24px} // Hero
    h1 "Slow mornings" {font-size:64px}
    p "Breakfast from seven." {font-size:18px}
"""


def policy_rules():
	return "# House rules\nNo casinos."


def refuse_on_save(doc, method=None):
	frappe.throw(_("Not on this host"))


class TestPageTools(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.route = f"mcp-{frappe.generate_hash(length=6)}"
		self.page_id = make_page("Morning", self.route, [heading("mcphead01", "Hello")])

	def text(self, name: str, **arguments) -> str:
		return call(name, arguments).text

	def test_list_pages_names_each_page_and_its_state(self):
		text = self.text("list_pages")
		self.assertIn(f"{self.page_id} 'Morning' /{self.route} (not published)", text)

	def test_read_page_gives_refs_and_one_block_on_request(self):
		text = self.text("read_page", page=self.route)
		self.assertIn('h1 "Hello"', text)
		self.assertIn('@mcph h1 "Hello"', text)
		block = self.text("read_page", page=self.page_id, block="mcphead01")
		self.assertIn('@mcph h1 "Hello"', block)
		with self.assertRaisesRegex(ToolError, "no block"):
			call("read_page", {"page": self.page_id, "block": "nothere"})

	def test_edit_page_saves_the_draft(self):
		text = self.text("edit_page", page=self.page_id, ops='@mcphead01 "Good morning"')
		self.assertIn("Applied 1 op", text)
		self.assertEqual(load_page_root(self.page_id)["children"][0]["innerHTML"], "Good morning")

	def test_an_edit_that_changes_nothing_is_an_error(self):
		with self.assertRaisesRegex(ToolError, "Nothing changed"):
			call("edit_page", {"page": self.page_id, "ops": '@nosuchblock "x"'})
		self.assertEqual(load_page_root(self.page_id)["children"][0]["innerHTML"], "Hello")

	def test_a_page_bob_is_changing_is_left_alone(self):
		with locks.guard(locks.page_key(self.page_id), 60):
			with self.assertRaisesRegex(ToolError, "Bob"):
				call("edit_page", {"page": self.page_id, "ops": '@mcphead01 "x"'})

	def test_write_page_replaces_the_blocks(self):
		text = self.text("write_page", page=self.page_id, markup=PAGE)
		self.assertIn("Wrote page", text)
		self.assertIn('h1 "Slow mornings"', text)
		self.assertEqual(load_page_root(self.page_id)["children"][0]["blockName"], "Hero")
		with self.assertRaisesRegex(ToolError, "No blocks"):
			call("write_page", {"page": self.page_id, "markup": "   "})

	def test_create_page_builds_it_in_the_same_call(self):
		route = f"{self.route}-new"
		text = self.text("create_page", title="New", route=route, markup=PAGE)
		self.assertIn("Created page", text)
		self.assertTrue(frappe.db.get_value("Builder Page", {"route": route}, "draft_blocks"))
		with self.assertRaisesRegex(ToolError, "taken"):
			call("create_page", {"title": "Again", "route": self.route})

	def test_publish_page_puts_the_draft_live(self):
		with patch("frappe.publish_realtime") as publish_realtime:
			self.assertTrue(self.text("publish_page", page=self.page_id).startswith("Published"))
		event, data = publish_realtime.call_args.args
		self.assertEqual((event, data["resources"]), (f"ai_chat_refetch_{self.page_id}", ["page"]))
		self.assertEqual(frappe.db.get_value("Builder Page", self.page_id, "published"), 1)
		self.assertIn("ALREADY LIVE", self.text("publish_page", page=self.page_id))

	def test_a_write_holds_the_open_editor_until_the_publish(self):
		with patch("frappe.publish_realtime") as publish_realtime:
			self.text("edit_page", page=self.page_id, ops='@mcphead01 "Good morning"')
			self.text("write_page", page=self.page_id, markup=PAGE)
			self.text("publish_page", page=self.page_id)
		holds = [
			c.args[1]["seconds"]
			for c in publish_realtime.call_args_list
			if c.args[0] == f"ai_chat_agent_{self.page_id}"
		]
		self.assertEqual(holds, [HOLD_SECONDS, HOLD_SECONDS, 0])

	def test_a_refused_write_leaves_the_editor_alone(self):
		with patch("frappe.publish_realtime") as publish_realtime:
			with self.assertRaises(ToolError):
				call("edit_page", {"page": self.page_id, "ops": '@nosuchblock "x"'})
		self.assertFalse(publish_realtime.called)

	def test_a_refusal_comes_back_as_an_error_with_the_call_undone(self):
		hooks = {"Builder Page": {"validate": [f"{__name__}.refuse_on_save"]}}
		with (
			patch.object(frappe.local, "doc_events_hooks", hooks, create=True),
			patch.object(frappe.db, "rollback") as rollback,
		):
			self.assertEqual(outcome("publish_page", {"page": self.page_id}), {"error": "Not on this host"})
		rollback.assert_called_once()

	def test_arguments_are_checked(self):
		for arguments, why in (
			({"page": self.page_id, "extra": 1}, "takes no argument extra"),
			({}, "needs page"),
			({"page": 7}, "page must be a string"),
			({"page": self.page_id, "viewport": "watch"}, "viewport must be one of"),
		):
			with self.subTest(why=why), self.assertRaisesRegex(ToolError, why):
				call("preview_page", arguments)
		with self.assertRaisesRegex(ToolError, "no tool"):
			call("delete_everything", {})

	def test_a_user_without_access_is_refused(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaisesRegex(ToolError, "permission"):
				call("edit_page", {"page": self.page_id, "ops": '@mcphead01 "x"'})
		finally:
			frappe.set_user("Administrator")


class TestGuides(IntegrationTestCase):
	def test_guides_carry_bobs_markup_and_build_rules(self):
		self.assertIn("# Page markup", call("get_guide", {"topic": "markup"}).text)
		build = call("get_guide", {"topic": "build"}).text
		self.assertIn("Layout systems", build)
		self.assertNotIn("Build the page now", build)

	def test_instructions_end_with_the_hosts_rules(self):
		with patch("builder.ai.host_policy.host_hook", return_value=policy_rules):
			self.assertTrue(tools.instructions().endswith("No casinos."))

	def test_definitions_are_mcp_tools(self):
		definitions = {tool["name"]: tool for tool in tools.definitions()}
		self.assertTrue(definitions["read_page"]["annotations"]["readOnlyHint"])
		self.assertTrue(definitions["write_page"]["annotations"]["destructiveHint"])
		self.assertEqual(definitions["edit_page"]["inputSchema"]["required"], ["page", "ops"])
