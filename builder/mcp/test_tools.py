"""Bob's tools over MCP (builder.mcp.tools). Each call is a request of its own, so nothing but the page, the
lock and the style sets may carry over from one to the next. A change names the page version it was written for."""

import re
from dataclasses import replace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import locks
from builder.ai.agent.registry import build_default_registry
from builder.ai.page_writer import load_page_root, save_draft_blocks
from builder.ai.session import page_home
from builder.ai.test_page_changes import heading, make_page
from builder.mcp import tools
from builder.mcp.tools import call, catalog
from builder.mcp.tools.context import AGENT_SNAPSHOT_KEY, get_page_version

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

	def version(self, page_id: str | None = None) -> str:
		return get_page_version(page_id or self.page_id)

	def edit_in_editor(self, text: str) -> None:
		root = load_page_root(self.page_id)
		root["children"][0]["innerHTML"] = text
		save_draft_blocks(self.page_id, root)

	def test_a_reply_about_a_page_ends_with_its_version(self):
		read = self.text("read_page", page=self.page_id)
		self.assertTrue(read.endswith(f"Page version: {self.version()}"))
		edited = self.call("edit_page", page=self.page_id, ops='@mcphead01 "Hi"', version=self.version())
		self.assertTrue(edited["text"].endswith(f"Page version: {self.version()}"))
		# a client that reads results as data gets it from MCP's structuredContent
		self.assertEqual(edited["structured"], {"page_version": self.version()})
		self.assertNotIn(self.version(), read)

	def test_a_change_for_a_version_changed_since_is_refused_with_the_page(self):
		for name, arguments in (("edit_page", {"ops": '@mcphead01 "Hi"'}), ("write_page", {"markup": PAGE})):
			with self.subTest(tool=name):
				seen = self.version()
				self.edit_in_editor(f"Edited before {name}")
				refused = self.call(name, page=self.page_id, version=seen, **arguments)["error"]
				self.assertTrue(refused.startswith(call.WRITE_REFUSED.format(version=seen)))
				self.assertIn(f'"Edited before {name}"', refused)
				self.assertTrue(refused.endswith(f"Page version: {self.version()}"))
				self.assertEqual(self.first_block()["innerHTML"], f"Edited before {name}")

	def test_two_agents_on_one_page_each_see_the_others_change(self):
		seen = self.version()
		self.text("edit_page", page=self.page_id, ops='@mcphead01 "First"', version=seen)
		refused = self.call("edit_page", page=self.page_id, ops='@mcphead01 "Second"', version=seen)
		self.assertIn('"First"', refused["error"])
		self.text("edit_page", page=self.page_id, ops='@mcphead01 "Second"', version=self.version())
		self.assertEqual(self.first_block()["innerHTML"], "Second")

	def test_an_editor_saving_the_page_as_it_was_keeps_its_version(self):
		seen = self.version()
		save_draft_blocks(self.page_id, load_page_root(self.page_id))
		self.text("edit_page", page=self.page_id, ops='@mcphead01 "Hi"', version=seen)

	def test_an_edit_lands_in_the_draft_and_on_an_open_editor(self):
		self.assertIn('h1 "Hello"', self.text("read_page", page=self.route))
		with patch("frappe.publish_realtime") as publish_realtime:
			self.assertIn(
				"Applied 1 op",
				self.text("edit_page", page=self.page_id, ops='@mcphead01 "Hi"', version=self.version()),
			)
		self.assertEqual(self.first_block()["innerHTML"], "Hi")
		events = [call.args[0] for call in publish_realtime.call_args_list]
		self.assertIn(f"ai_chat_tool_batch_{page_home(self.page_id)}", events)

	def test_an_edit_can_name_a_style_set_an_earlier_read_showed(self):
		cards = "".join(
			f'  h2 "{n}" {{font-size:64px;line-height:1;color:red;margin:0px}}\n'
			for n in ("One", "Two", "Three")
		)
		self.text("write_page", page=self.page_id, markup=f"div // body\n{cards}", version=self.version())
		self.assertIn("$s1 {", self.text("read_page", page=self.page_id))
		self.text("edit_page", page=self.page_id, ops='add @root\n  h3 $s1 "Three"', version=self.version())
		self.assertEqual(load_page_root(self.page_id)["children"][-1]["baseStyles"]["fontSize"], "64px")

	def test_a_write_keeps_the_page_until_its_request_commits(self):
		key = locks.page_key(self.page_id)
		tools.run("edit_page", {"page": self.page_id, "ops": '@mcphead01 "Hi"', "version": self.version()})
		self.assertTrue(locks.held(key))
		frappe.db.after_commit.run()
		self.assertFalse(locks.held(key))

	def test_writes_in_a_row_share_one_snapshot_that_version_history_shows(self):
		for text in ("One", "Two"):
			self.text("edit_page", page=self.page_id, ops=f'@mcphead01 "{text}"', version=self.version())
		snapshots = self.snapshots()
		self.assertEqual([(s.snapshot_type, s.label) for s in snapshots], [("Agent", "Autosave (MCP)")])
		self.assertIn("Hello", snapshots[0].data)
		frappe.cache.delete_value(AGENT_SNAPSHOT_KEY.format(user=frappe.session.user, page=self.page_id))
		self.text("edit_page", page=self.page_id, ops='@mcphead01 "Three"', version=self.version())
		self.assertIn("Two", self.snapshots()[0].data)
		self.assertEqual(len(self.snapshots()), 2)

	def snapshots(self) -> list:
		return frappe.get_all(
			"Builder Snapshot",
			filters={"reference_name": self.page_id},
			fields=["snapshot_type", "label", "data"],
			order_by="creation desc",
		)

	def test_a_page_bob_works_on_can_be_read_and_not_changed(self):
		with locks.guard(locks.page_key(self.page_id), 60):
			refused = self.call("edit_page", page=self.page_id, ops='@mcphead01 "Hi"', version=self.version())
			self.assertIn("still working on this page", refused["error"])
			self.text("read_page", page=self.page_id)
		self.assertEqual(self.first_block()["innerHTML"], "Hello")

	def test_a_new_page_is_created_written_and_published(self):
		created = self.text("create_page", title="Visit", route=f"{self.route}/visit")
		page_id = created.split()[2].rstrip(".")
		self.assertTrue(created.endswith(f"Page version: {self.version(page_id)}"))
		written = self.text("write_page", page=page_id, markup=PAGE, version=self.version(page_id))
		self.assertIn("Slow mornings", written)
		self.assertFalse(frappe.db.get_value("Builder Page", page_id, "published"))
		self.assertIn("Published Visit", self.text("publish_page", page=page_id))
		self.assertTrue(frappe.db.get_value("Builder Page", page_id, "published"))

	def test_a_taken_route_and_empty_markup_are_errors(self):
		self.assertIn("taken", self.call("create_page", title="Again", route=self.route)["error"])
		self.assertIn(
			"no blocks",
			self.call("write_page", page=self.page_id, markup="  ", version=self.version())["error"],
		)

	def test_a_preview_comes_back_as_images(self):
		image = {"caption": "c", "data_url": "data:image/webp;base64,AAAA"}

		def preview(ctx, args):
			ctx.pending_images.append(image)
			return f"Sees images: {ctx.sees_images}"

		tool = build_default_registry().get("preview_page")
		with patch.object(tool, "handler", preview):
			outcome = self.call("preview_page", page=self.page_id)
		self.assertEqual(outcome["images"], [{"mimeType": "image/webp", "data": "AAAA"}])
		self.assertTrue(outcome["text"].startswith("Sees images: True\n\nPage version: "))

	def test_a_call_that_does_nothing_is_an_error_that_says_how_to_go_on(self):
		refused = self.call("edit_page", page=self.page_id, ops='@nosuch "x"', version=self.version())
		self.assertIn("@nosuch not found", refused["error"])
		self.assertIn("read_guide('markup')", refused["error"])
		self.assertNotIn("structured", refused)
		missing = self.call("query_records", doctype="No Such Thing")["error"]
		self.assertEqual(missing, "FAILED: DocType 'No Such Thing' not found.")

	def test_a_tool_that_asks_first_proposes_and_changes_only_once_approved(self):
		proposal = tools.run("set_home_page", {"route": self.route}, asks_user=True)
		self.assertEqual(
			proposal, {"confirm": f"Set the site home page to '{self.route}'?", "args": {"route": self.route}}
		)
		self.assertNotEqual(frappe.db.get_single_value("Builder Settings", "home_page"), self.route)
		self.assertNotIn("error", tools.apply("set_home_page", proposal["args"]))
		self.assertEqual(frappe.db.get_single_value("Builder Settings", "home_page"), self.route)

	def test_a_form_proposal_names_its_page(self):
		arguments = {"doctype_name": "MCP Signup", "fields": [{"fieldname": "email", "fieldtype": "Data"}]}
		proposal = tools.run(
			"connect_form", {"page": self.route, "form_selector": "form", **arguments}, asks_user=True
		)
		self.assertEqual(proposal["args"]["page_id"], self.page_id)

	def test_a_declined_proposal_and_a_user_who_cannot_apply_are_errors(self):
		declined = tools.run("seed_sample_data", {"doctype": "No Such Type", "rows": [{}]}, asks_user=True)
		self.assertTrue(declined["error"].startswith("DECLINED"))
		with patch("frappe.has_permission", side_effect=frappe.PermissionError("Not permitted")):
			self.assertEqual(
				tools.run("set_home_page", {"route": "x"}, asks_user=True), {"error": "Not permitted"}
			)
			self.assertEqual(tools.apply("set_home_page", {"route": "x"}), {"error": "Not permitted"})
		self.assertIn("Unknown pending action", tools.apply("edit_page", {})["error"])

	def test_arguments_are_checked_before_the_tool_runs(self):
		for arguments, why in (
			({"page": self.page_id}, "Missing argument: ops, version."),
			({"page": self.page_id, "ops": "x", "version": "v", "reply": "Done"}, "('reply' was unexpected)"),
			(
				{"page": self.page_id, "ops": ["x"], "version": "v"},
				"Wrong argument ops: ['x'] is not of type",
			),
			({"page": "no-such-page", "ops": "x", "version": "v"}, "no page on this site"),
		):
			with self.subTest(why=why):
				self.assertIn(why, self.call("edit_page", **arguments)["error"])
		wrong_type = self.call("set_design_token", token_name="Ink", value="#111", type="Colour")["error"]
		self.assertEqual(wrong_type, "Wrong argument type: 'Colour' is not one of ['Color', 'Font'].")

	def test_a_page_the_user_cannot_edit_is_refused(self):
		with patch("frappe.has_permission", side_effect=frappe.PermissionError("Not permitted")):
			refused = self.call("edit_page", page=self.page_id, ops='@mcphead01 "Hi"', version=self.version())
		self.assertEqual(refused, {"error": "Not permitted"})
		self.assertEqual(self.first_block()["innerHTML"], "Hello")

	def test_a_call_that_crashes_is_undone(self):
		tool = build_default_registry().get("edit_page")
		with patch.object(tool, "handler", side_effect=RuntimeError), self.assertRaises(RuntimeError):
			tools.run("edit_page", {"page": self.page_id, "ops": "x", "version": self.version()})
		self.rollback.assert_called_once()
		frappe.db.after_rollback.run()
		self.assertFalse(locks.held(locks.page_key(self.page_id)))

	@patch("builder.ai.agent.tools.preview.capture_with_contrast", side_effect=RuntimeError("no browser"))
	@patch("builder.mcp.tools.catalog.get_installed_workspaces", return_value=[])
	def test_every_tool_runs_on_what_a_call_gives_it(self, *mocks):
		# a handler that reads a part of a chat turn that a call stubs raises here, not for an agent
		for name, offered in catalog.get_offered_tools(asks_user=True).items():
			with self.subTest(tool=name):
				outcome = tools.run(name, self.sample_arguments(offered.input_schema), asks_user=True)
				frappe.db.after_commit.run()
				self.assertTrue({"text", "error", "confirm"} & set(outcome))

	def sample_arguments(self, schema: dict) -> dict:
		return {name: self.sample_argument(name, schema["properties"][name]) for name in schema["required"]}

	def sample_argument(self, name: str, spec: dict):
		if name == "page":
			return self.page_id
		if name == "version":
			return self.version()
		if spec.get("enum"):
			return spec["enum"][0]
		return {"integer": 1, "array": [], "object": {}}.get(spec.get("type"), "x")


class TestDefinitions(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		# the site's other apps add tools of their own (test_app_tools)
		self.enterContext(patch("builder.mcp.tools.catalog.get_installed_workspaces", return_value=[]))

	def test_a_page_tool_names_its_page_and_takes_no_turn_argument(self):
		listed = {tool["name"]: tool for tool in tools.definitions()}
		self.assertEqual(listed["edit_page"]["inputSchema"]["required"], ["page", "ops", "version"])
		self.assertEqual(listed["write_page"]["inputSchema"]["required"], ["page", "markup", "version"])
		self.assertNotIn("reply", listed["edit_page"]["inputSchema"]["properties"])
		self.assertEqual(list(listed["publish_page"]["inputSchema"]["properties"]), ["page"])
		self.assertTrue(listed["read_page"]["annotations"]["readOnlyHint"])
		self.assertFalse(listed["write_page"]["annotations"]["readOnlyHint"])

	def test_no_tool_that_asks_the_user_or_calls_a_model_is_offered(self):
		for name, offered in catalog.get_offered_tools().items():
			with self.subTest(tool=name):
				tool = offered.tool
				self.assertEqual((tool.side, tool.artifact, tool.needs_approval), ("server", None, None))

	def test_every_tool_has_a_title_and_hints_for_the_client(self):
		for listed in tools.definitions(asks_user=True):
			with self.subTest(tool=listed["name"]):
				self.assertTrue(listed["title"])
				# Builder's tools reach no system outside the site
				self.assertIs(listed["annotations"]["openWorldHint"], False)
		listed = {listed["name"]: listed for listed in tools.definitions()}
		self.assertEqual(
			(listed["read_page"]["title"], listed["edit_page"]["title"]), ("Read page", "Edit page")
		)
		self.assertEqual(listed["read_page"]["annotations"], {"readOnlyHint": True, "openWorldHint": False})
		hints = {name: listed[name]["annotations"] for name in ("create_page", "edit_page", "publish_page")}
		self.assertEqual(
			{name: (hint["destructiveHint"], hint["idempotentHint"]) for name, hint in hints.items()},
			{"create_page": (False, False), "edit_page": (True, False), "publish_page": (True, True)},
		)

	def test_a_page_tool_declares_the_version_it_gives_back(self):
		listed = {tool["name"]: tool for tool in tools.definitions(asks_user=True)}
		self.assertEqual(listed["edit_page"]["outputSchema"]["required"], ["page_version"])
		# it replies after the user answers, about no page
		self.assertNotIn("outputSchema", listed["connect_form"])
		self.assertNotIn("outputSchema", listed["query_records"])

	def test_builders_tools_are_told_without_bobs_chat(self):
		chat_words = re.compile(
			r"\b(turns?|rounds?|cards?|chat|open page|generate_page|present_ui|open_workspace)\b", re.I
		)
		for listed in tools.definitions(asks_user=True):
			with self.subTest(tool=listed["name"]):
				self.assertIsNone(chat_words.search(listed["description"]))

	def test_a_host_that_asks_the_user_gets_the_tools_that_ask_first(self):
		asking = {d["name"]: d for d in tools.definitions(asks_user=True)}
		asked_first = {
			"set_home_page",
			"edit_global_settings",
			"create_doctype",
			"seed_sample_data",
			"connect_form",
		}
		self.assertEqual(set(asking) - {d["name"] for d in tools.definitions()}, asked_first)
		self.assertEqual(
			{name for name in asked_first if "page" in asking[name]["inputSchema"]["required"]},
			{"connect_form"},
		)

	def test_what_only_mcp_reads_stays_out_of_bobs_schemas(self):
		# they open the prompt the provider caches
		registry = build_default_registry()
		for tool in (registry.get(name) for name in registry.names()):
			with self.subTest(tool=tool.name):
				changed = replace(tool, on_page=not tool.on_page, mcp_description="An agent's text.")
				self.assertEqual(changed.schema(), tool.schema())

	def test_every_guide_is_there(self):
		for name in tools.pages.GUIDES:
			self.assertNotIn("error", tools.run("read_guide", {"name": name}))
