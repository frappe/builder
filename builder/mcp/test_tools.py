"""Bob's tools over MCP (builder.mcp.tools). Each call is a request of its own, so nothing but the page, the
lock and the style sets may carry over from one to the next."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import locks
from builder.ai.agent.registry import build_default_registry
from builder.ai.page_writer import load_page_root
from builder.ai.session import page_home
from builder.ai.test_page_changes import heading, make_page
from builder.mcp import tools

PAGE = """div {display:flex;flex-direction:column;width:100%} // body
  section {padding:64px 24px} // Hero
    h1 "Slow mornings" {font-size:64px}
    p "Breakfast from seven." {font-size:18px}
"""


class TestTools(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.route = f"mcp-{frappe.generate_hash(length=6)}"
		self.page_id = make_page("Morning", self.route, [heading("mcphead01", "Hello")])
		# a refused call rolls back, which would take this test's page with it
		self.rollback = self.enterContext(patch.object(frappe.db, "rollback"))

	def call(self, name: str, **arguments) -> dict:
		outcome = tools.run(name, arguments)
		frappe.db.after_commit.run()  # the request's commit
		return outcome

	def text(self, name: str, **arguments) -> str:
		outcome = self.call(name, **arguments)
		self.assertNotIn("error", outcome)
		return outcome["text"]

	def first_block(self) -> dict:
		return load_page_root(self.page_id)["children"][0]

	def test_an_edit_lands_in_the_draft_and_on_an_open_editor(self):
		self.assertIn('h1 "Hello"', self.text("read_page", page=self.route))
		with patch("frappe.publish_realtime") as publish_realtime:
			self.assertIn("Applied 1 op", self.text("edit_page", page=self.page_id, ops='@mcphead01 "Hi"'))
		self.assertEqual(self.first_block()["innerHTML"], "Hi")
		events = [call.args[0] for call in publish_realtime.call_args_list]
		self.assertIn(f"ai_chat_tool_batch_{page_home(self.page_id)}", events)

	def test_an_edit_can_name_a_style_set_an_earlier_read_showed(self):
		cards = "".join(
			f'  h2 "{n}" {{font-size:64px;line-height:1;color:red;margin:0px}}\n'
			for n in ("One", "Two", "Three")
		)
		self.text("write_page", page=self.page_id, markup=f"div // body\n{cards}")
		self.assertIn("$s1 {", self.text("read_page", page=self.page_id))
		self.text("edit_page", page=self.page_id, ops='add @root\n  h3 $s1 "Three"')
		self.assertEqual(load_page_root(self.page_id)["children"][-1]["baseStyles"]["fontSize"], "64px")

	def test_a_write_keeps_the_page_until_its_request_commits(self):
		key = locks.page_key(self.page_id)
		tools.run("edit_page", {"page": self.page_id, "ops": '@mcphead01 "Hi"'})
		self.assertTrue(locks.held(key))
		frappe.db.after_commit.run()
		self.assertFalse(locks.held(key))

	def test_a_page_bob_works_on_can_be_read_and_not_changed(self):
		with locks.guard(locks.page_key(self.page_id), 60):
			refused = self.call("edit_page", page=self.page_id, ops='@mcphead01 "Hi"')
			self.assertIn("still working on this page", refused["error"])
			self.text("read_page", page=self.page_id)
		self.assertEqual(self.first_block()["innerHTML"], "Hello")

	def test_a_new_page_is_created_written_and_published(self):
		created = self.text("create_page", title="Visit", route=f"{self.route}/visit")
		page_id = created.split()[2].rstrip(".")
		self.assertIn("Slow mornings", self.text("write_page", page=page_id, markup=PAGE))
		self.assertFalse(frappe.db.get_value("Builder Page", page_id, "published"))
		self.assertIn("Published Visit", self.text("publish_page", page=page_id))
		self.assertTrue(frappe.db.get_value("Builder Page", page_id, "published"))

	def test_a_taken_route_and_empty_markup_are_errors(self):
		self.assertIn("taken", self.call("create_page", title="Again", route=self.route)["error"])
		self.assertIn("no blocks", self.call("write_page", page=self.page_id, markup="  ")["error"])

	def test_a_preview_comes_back_as_images(self):
		image = {"caption": "c", "data_url": "data:image/webp;base64,AAAA"}

		def preview(ctx, args):
			ctx.pending_images.append(image)
			return f"Sees images: {ctx.sees_images}"

		tool = build_default_registry().get("preview_page")
		with patch.object(tool, "handler", preview):
			outcome = self.call("preview_page", page=self.page_id)
		self.assertEqual(
			outcome, {"text": "Sees images: True", "images": [{"mimeType": "image/webp", "data": "AAAA"}]}
		)

	def test_an_edit_that_changes_nothing_is_an_error(self):
		self.assertIn(
			"@nosuch not found", self.call("edit_page", page=self.page_id, ops='@nosuch "x"')["error"]
		)

	def test_arguments_are_checked_before_the_tool_runs(self):
		for arguments, why in (
			({"page": self.page_id}, "Missing argument: ops."),
			({"page": self.page_id, "ops": "x", "reply": "Done"}, "Unknown argument: reply."),
			({"page": "no-such-page", "ops": "x"}, "no page on this site"),
		):
			with self.subTest(why=why):
				self.assertIn(why, self.call("edit_page", **arguments)["error"])

	def test_a_page_the_user_cannot_edit_is_refused(self):
		with patch("frappe.has_permission", side_effect=frappe.PermissionError("Not permitted")):
			refused = self.call("edit_page", page=self.page_id, ops='@mcphead01 "Hi"')
		self.assertEqual(refused, {"error": "Not permitted"})
		self.assertEqual(self.first_block()["innerHTML"], "Hello")

	def test_a_call_that_crashes_is_undone(self):
		tool = build_default_registry().get("edit_page")
		with patch.object(tool, "handler", side_effect=RuntimeError), self.assertRaises(RuntimeError):
			tools.run("edit_page", {"page": self.page_id, "ops": "x"})
		self.rollback.assert_called_once()
		frappe.db.after_rollback.run()
		self.assertFalse(locks.held(locks.page_key(self.page_id)))


class TestDefinitions(IntegrationTestCase):
	def test_a_page_tool_names_its_page_and_takes_no_turn_argument(self):
		listed = {tool["name"]: tool for tool in tools.definitions()}
		self.assertEqual(listed["edit_page"]["inputSchema"]["required"], ["page", "ops"])
		self.assertNotIn("reply", listed["edit_page"]["inputSchema"]["properties"])
		self.assertEqual(list(listed["publish_page"]["inputSchema"]["properties"]), ["page"])
		self.assertTrue(listed["read_page"]["annotations"]["readOnlyHint"])
		self.assertFalse(listed["write_page"]["annotations"]["readOnlyHint"])

	def test_no_tool_that_asks_the_user_or_calls_a_model_is_offered(self):
		for tool, _on_page in tools.get_tools().values():
			with self.subTest(tool=tool.name):
				self.assertEqual((tool.side, tool.artifact, tool.needs_approval), ("server", None, None))

	def test_every_guide_is_there(self):
		for name in tools.pages.GUIDES:
			self.assertNotIn("error", tools.run("read_guide", {"name": name}))
