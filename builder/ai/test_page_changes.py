import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import auto_publish, llm
from builder.ai.agent.edits import EditScript
from builder.ai.agent.loop import AgentRunner, CancelledError
from builder.ai.agent.page.context import PageContext
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.page_changes import PageChanges, apply_page_changes
from builder.ai.agent.tools.blocks import hold_other_page_edit
from builder.ai.agent.tools.data import DataScriptTrial
from builder.ai.agent.tools.settings import emit_refetch
from builder.ai.api import confirm_pending_settings
from builder.ai.page_writer import load_page_root
from builder.ai.session import AISession, page_home
from builder.builder.doctype.builder_page.builder_page import BuilderPage


def make_page(title: str, route: str, children: list, folder: str = "") -> str:
	root = {"blockId": "root", "element": "div", "originalElement": "body", "children": children}
	return (
		frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": title,
				"route": route,
				"project_folder": folder,
				"draft_blocks": json.dumps([root]),
			}
		)
		.insert()
		.name
	)


def heading(block_id: str, text: str) -> dict:
	return {"blockId": block_id, "element": "h1", "innerHTML": text, "baseStyles": {}}


def texts(page_id: str) -> dict:
	return {c["blockId"]: c.get("innerHTML") for c in load_page_root(page_id)["children"]}


def chunk(content=None, tool_calls=None, finish_reason=None):
	delta = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content=None)
	return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)], usage=None)


def tool_call(name: str, args: dict, index: int = 0):
	function = SimpleNamespace(name=name, arguments=json.dumps(args))
	return SimpleNamespace(index=index, id=f"call_{name}_{index}", function=function)


class ScriptedModel:
	"""Answers each tool round with the next scripted step: tool calls, a reply, or an
	exception to raise."""

	def __init__(self, *rounds):
		self.rounds = list(rounds)
		self.messages = []

	def __call__(self, *args, **kwargs):
		# the loop's conversation, as the model was last sent it
		self.messages = args[1] if len(args) > 1 else []
		step = self.rounds.pop(0)
		if isinstance(step, BaseException):
			raise step
		if isinstance(step, str):
			return iter([chunk(content=step, finish_reason="stop")])
		calls = [tool_call(name, args, i) for i, (name, args) in enumerate(step)]
		return iter([chunk(tool_calls=calls, finish_reason="tool_calls")])


class TestPageChanges(IntegrationTestCase):
	def setUp(self):
		self.open_page = make_page("Home", "mp-home", [heading("homehead1", "Welcome")], folder="")
		self.other = make_page(
			"About", "mp-about", [heading("abouthead1", "About us"), heading("aboutfoot1", "© 2024")]
		)

	def test_an_edit_to_another_page_is_checked_but_not_saved(self):
		changes = PageChanges()

		content, lines = changes.edit(self.other, '@abouthead1 "Our story"', {})

		self.assertIn("NOT APPLIED YET", content)
		self.assertEqual(lines, ["Change “About us” to “Our story”"])
		self.assertEqual(texts(self.other)["abouthead1"], "About us")
		self.assertEqual(changes.tree_of(self.other).resolve("abouthead1")["innerHTML"], "Our story")

	def test_a_bad_ref_comes_back_and_holds_nothing(self):
		changes = PageChanges()

		content, lines = changes.edit(self.other, '@nosuchblock "x"', {})

		self.assertIn("FAILED", content)
		self.assertEqual(lines, [])
		self.assertFalse(changes)

	def test_checking_an_edit_writes_nothing_even_when_a_tool_would(self):
		def write_then_report(script, text):
			frappe.db.set_value("Builder Page", self.open_page, "page_title", "Written while checking")
			return "Applied 0 op(s).", []

		with patch.object(EditScript, "run", write_then_report):
			PageChanges().edit(self.other, "@abouthead1 {color:red}", {})

		self.assertEqual(frappe.db.get_value("Builder Page", self.open_page, "page_title"), "Home")

	def test_apply_lands_the_edit_on_the_page_as_it_is_now(self):
		changes = PageChanges()
		changes.edit(self.other, '@abouthead1 "Our story"', {})
		root = load_page_root(self.other)
		root["children"][1]["innerHTML"] = "© 2026"  # the user edited meanwhile
		frappe.db.set_value("Builder Page", self.other, "draft_blocks", json.dumps([root]))

		outcome, results = apply_page_changes(changes.payload())

		self.assertEqual(texts(self.other), {"abouthead1": "Our story", "aboutfoot1": "© 2026"})
		self.assertEqual(results[0]["status"], "changed")
		self.assertIn("Changed “About” (/mp-about)", outcome)
		self.assertTrue(
			frappe.db.exists("Builder Snapshot", {"reference_name": self.other, "snapshot_type": "AI"})
		)

	def test_apply_leaves_a_page_alone_when_its_block_is_gone(self):
		changes = PageChanges()
		changes.edit(self.other, '@abouthead1 "Our story"', {})
		root = load_page_root(self.other)
		root["children"] = root["children"][1:]
		frappe.db.set_value("Builder Page", self.other, "draft_blocks", json.dumps([root]))

		outcome, results = apply_page_changes(changes.payload())

		self.assertEqual(results[0]["status"], "failed")
		self.assertIn("changed after I read it (a block it changes is gone)", results[0]["detail"])
		self.assertIn("nothing was changed there", outcome)
		self.assertEqual(texts(self.other), {"aboutfoot1": "© 2024"})

	def test_blocks_added_while_checking_keep_their_ids_for_later_edits(self):
		changes = PageChanges()
		changes.edit(self.other, 'add @root\n  p "Fresh"', {})
		added = changes.tree_of(self.other).root["children"][-1]["blockId"]
		changes.edit(self.other, f"@{added} {{color:#123456}}", {})

		apply_page_changes(changes.payload())

		block = load_page_root(self.other)["children"][-1]
		self.assertEqual((block["blockId"], block["innerHTML"]), (added, "Fresh"))
		self.assertEqual(block["baseStyles"]["color"], "#123456")

	def test_a_new_page_is_proposed_then_created_in_the_open_pages_folder(self):
		folder = frappe.get_doc({"doctype": "Builder Project Folder", "folder_name": "MP Site"}).insert().name
		changes = PageChanges(folder)

		self.assertIn("FAILED", changes.propose_page("Dup", "mp-about", "x"))
		self.assertIn("PROPOSED, NOT CREATED", changes.propose_page("Careers", "/mp-careers/", "Open roles"))
		self.assertFalse(frappe.db.exists("Builder Page", {"route": "mp-careers"}))

		_, results = apply_page_changes(changes.payload())

		page = frappe.db.get_value(
			"Builder Page", results[0]["page_id"], ["page_title", "route", "project_folder"], as_dict=True
		)
		self.assertEqual(
			(page.page_title, page.route, page.project_folder), ("Careers", "mp-careers", folder)
		)
		self.assertEqual((results[0]["status"], results[0]["brief"]), ("created", "Open roles"))

	def test_another_pages_settings_wait_for_the_ok_then_apply(self):
		changes = PageChanges()

		content, lines = changes.set_fields(
			self.other, {"page_title": "Our story", "meta_description": "Who"}
		)

		self.assertIn("NOT APPLIED YET", content)
		self.assertEqual(lines, ["Set the title to “Our story”", "Set the meta description"])
		self.assertEqual(frappe.db.get_value("Builder Page", self.other, "page_title"), "About")

		_, results = apply_page_changes(changes.payload())

		self.assertEqual(results[0]["status"], "changed")
		self.assertEqual(
			frappe.db.get_value("Builder Page", self.other, ["page_title", "meta_description"]),
			("Our story", "Who"),
		)

	def test_one_row_carries_a_pages_block_edits_and_settings(self):
		changes = PageChanges()
		changes.edit(self.other, '@abouthead1 "Our story"', {})
		changes.set_fields(self.other, {"page_title": "Draft"})
		changes.set_fields(self.other, {"page_title": "Our story"})

		row = changes.payload()["pages"][0]
		self.assertEqual(row["changes"], ["Change “About us” to “Our story”", "Set the title to “Our story”"])

		apply_page_changes(changes.payload())

		self.assertEqual(texts(self.other)["abouthead1"], "Our story")
		self.assertEqual(frappe.db.get_value("Builder Page", self.other, "page_title"), "Our story")

	def test_a_route_taken_before_the_ok_leaves_the_pages_settings_alone(self):
		changes = PageChanges()
		changes.set_fields(self.other, {"route": "mp-story", "page_title": "Story"})
		make_page("Story", "mp-story", [])

		_, results = apply_page_changes(changes.payload())

		self.assertEqual(results[0]["status"], "failed")
		self.assertIn("/mp-story was taken meanwhile", results[0]["detail"])
		self.assertEqual(frappe.db.get_value("Builder Page", self.other, "page_title"), "About")

	def test_a_page_with_no_blocks_takes_a_data_script(self):
		empty = frappe.get_doc(
			{"doctype": "Builder Page", "page_title": "Empty", "route": "mp-empty"}
		).insert()
		changes = PageChanges()
		changes.set_fields(empty.name, {"page_data_script": "data.title = 'Hello'"})

		_, results = apply_page_changes(changes.payload())

		self.assertEqual(results[0]["status"], "changed")
		self.assertEqual(
			frappe.db.get_value("Builder Page", empty.name, "page_data_script"), "data.title = 'Hello'"
		)

	def test_a_data_script_is_tried_as_the_editor_asks_for_page_data(self):
		asked = []
		frappe.form_dict.method = "run_doc_method"
		self.addCleanup(frappe.form_dict.pop, "method", None)

		with patch.object(
			BuilderPage, "get_app_page_data", lambda page: asked.append(frappe.form_dict.method) or {}
		):
			DataScriptTrial(self.other, "data.title = 'x'")

		self.assertEqual(asked, ["get_page_data"])
		self.assertEqual(frappe.form_dict.method, "run_doc_method")

	def test_a_data_scripts_title_is_the_share_title(self):
		page = frappe.get_doc("Builder Page", self.other)
		context = frappe._dict()

		page.set_meta_tags(context, {"title": "Trek in the Sahyadris"})

		self.assertEqual(context.metatags["title"], "Trek in the Sahyadris")
		self.assertEqual(context.metatags["description"], "Trek in the Sahyadris")

	def test_a_route_taken_before_the_ok_fails_only_that_page(self):
		changes = PageChanges()
		changes.propose_page("Careers", "mp-jobs", "Open roles")
		changes.edit(self.other, '@abouthead1 "Our story"', {})
		make_page("Jobs", "mp-jobs", [])

		_, results = apply_page_changes(changes.payload())

		self.assertEqual([r["status"] for r in results], ["failed", "changed"])
		self.assertIn("taken meanwhile", results[0]["detail"])


class TestPageChangesInATurn(IntegrationTestCase):
	"""A turn commits every round (AgentRunner.checkpoint). The commit is patched out so the
	class rollback removes what the turns write; until then rows stay, so routes are unique."""

	def setUp(self):
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		self.tag = frappe.generate_hash(length=6)
		self.open_page = make_page("Home", f"mpt-home-{self.tag}", [heading("homehead2", "Welcome")])
		self.other = make_page("About", f"mpt-about-{self.tag}", [heading("abouthead2", "About us")])
		self.session_id = AISession.create({"home": page_home(self.open_page)}).name
		self.events = []

	def run_turn(self, *rounds, next_builds=None, home=None):
		runner = AgentRunner(
			"change the about page",
			"m",
			"k",
			workspace=PageWorkspace(home or page_home(self.open_page), next_builds=next_builds),
			session_id=self.session_id,
		)
		record = lambda event, message, **kwargs: self.events.append((event, message))  # noqa: E731
		self.model = ScriptedModel(*rounds)
		with (
			patch.object(llm, "complete_with_tools", self.model),
			patch("frappe.publish_realtime", record),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()
		return runner

	def messages(self) -> list[dict]:
		return AISession.get(self.session_id).get_messages()

	def test_a_turn_ends_with_one_card_for_its_other_page_edits(self):
		self.run_turn(
			[("edit_other_page", {"page": f"mpt-about-{self.tag}", "ops": '@abouthead2 "Our story"'})],
			"I've prepared the new heading for About; apply it below.",
		)

		self.assertEqual(texts(self.other)["abouthead2"], "About us")
		reply, card = self.messages()[-2:]
		self.assertEqual(reply["content"], "I've prepared the new heading for About; apply it below.")
		self.assertEqual(
			(card["metadata"]["status"], card["metadata"]["kind"]), ("pending_action", "page_changes")
		)
		self.assertEqual(card["metadata"]["payload"]["pages"][0]["page_id"], self.other)
		self.assertIn(f"“About” (/mpt-about-{self.tag}): Change “About us” to “Our story”", card["content"])
		steps = [
			m for e, m in self.events if e.startswith("ai_chat_step") and m.get("tool") == "edit_other_page"
		]
		self.assertEqual(steps[0]["summary"], "Preparing changes to About")
		self.assertEqual(steps[-1]["summary"], "Prepared for About: Change “About us” to “Our story”")
		self.assertFalse([e for e, _ in self.events if e.startswith("ai_chat_tool_batch")])
		self.assertNotIn("revertSnapshot", reply["metadata"])

	def test_an_edit_to_another_page_that_changes_nothing_says_so(self):
		self.run_turn([("edit_other_page", {"page": self.other, "ops": '@nosuch "Our story"'})], "Ready.")

		steps = [
			m for e, m in self.events if e.startswith("ai_chat_step") and m.get("tool") == "edit_other_page"
		]
		self.assertEqual(steps[-1]["summary"], "No changes landed on About")
		self.assertNotEqual(self.messages()[-1]["metadata"].get("kind"), "page_changes")

	def test_an_edit_held_for_the_working_page_is_sent_back_to_edit_page(self):
		self.run_turn([("edit_other_page", {"page": self.open_page, "ops": '@homehead2 "Hello"'})], "Done.")

		self.assertEqual(texts(self.open_page)["homehead2"], "Welcome")
		results = [m["content"] for m in self.model.messages if m["role"] == "tool"]
		self.assertIn("Change it with edit_page", results[0])
		self.assertNotIn("kind", self.messages()[-1]["metadata"])

	def test_a_saved_draft_tells_open_views_of_the_page(self):
		from builder.ai.page_writer import save_draft_blocks

		with patch("frappe.publish_realtime") as publish:
			save_draft_blocks(self.other, load_page_root(self.other))

		self.assertEqual(publish.call_args.args[0], "list_update")
		self.assertEqual(publish.call_args.args[1]["name"], self.other)
		self.assertEqual(publish.call_args.kwargs["doctype"], "Builder Page")

	def chat_in_dashboard(self):
		self.session_id = AISession.create({"home": "dashboard"}).name

	def run_dashboard_turn(self, *rounds):
		return self.run_turn(*rounds, home="dashboard")

	def test_a_dashboard_chat_works_on_the_page_it_names(self):
		self.chat_in_dashboard()

		self.run_dashboard_turn(
			[("work_on_page", {"page": self.other})],
			[("edit_page", {"ops": '@abouthead2 "Our story"'})],
			"Done.",
		)

		self.assertEqual(texts(self.other)["abouthead2"], "Our story")
		reply = self.messages()[-1]["metadata"]
		self.assertEqual((reply["workingPage"]["page_id"], reply["pageId"]), (self.other, self.other))
		self.assertIn("revertSnapshot", reply)
		# the chat hears its events in the dashboard, and the page's editors hear the edits
		channels = {event.rsplit("_", 1)[1] for event, _ in self.events if event.startswith("ai_chat_")}
		self.assertEqual(channels, {"dashboard", page_home(self.other)})

	def test_a_dashboard_turn_works_on_one_page(self):
		runner = AgentRunner(
			"x",
			"m",
			"k",
			workspace=PageWorkspace("dashboard"),
			session_id=AISession.create({"home": "dashboard"}).name,
		)
		runner.workspace.open(runner)
		self.addCleanup(lambda: runner.workspace.close(runner))
		self.assertIn("generate_page", runner.tool_context.held_back)

		context = runner.workspace.take(runner.tool_context, self.other)
		second = runner.workspace.take(runner.tool_context, self.open_page)

		self.assertIn(f"id {self.other}", context)
		self.assertIn("outside the editor", context)
		self.assertNotIn("generate_page", runner.tool_context.held_back)
		self.assertIn("FAILED", second)
		self.assertEqual(runner.workspace.page_id, self.other)

	def test_the_next_dashboard_turn_hears_of_the_last_working_page(self):
		self.chat_in_dashboard()
		self.run_dashboard_turn([("work_on_page", {"page": self.other})], "Read it.")

		runner = AgentRunner("x", "m", "k", workspace=PageWorkspace("dashboard"), session_id=self.session_id)
		context = PageContext(runner.workspace).text(runner)

		self.assertIn(f"work_on_page('{self.other}')", context)

	def test_a_page_approved_in_the_dashboard_builds_there(self):
		self.chat_in_dashboard()
		runner = AgentRunner("build", "m", "k", workspace=PageWorkspace("dashboard", page_id=self.other))

		self.assertTrue(runner.workspace.off_screen)
		self.assertEqual(
			(runner.events.channel, runner.workspace.build_page["page_id"]), ("dashboard", self.other)
		)
		self.assertIn(
			"A new page the user approved. The user is outside the editor",
			PageContext(runner.workspace).open_page_text(runner),
		)

	def test_the_editors_changed_blocks_land_on_the_reply_not_the_card(self):
		self.run_turn([("edit_other_page", {"page": self.other, "ops": '@abouthead2 "Our story"'})], "Ready.")

		AISession.get(self.session_id).update_last_assistant_metadata({"affectedBlocks": [{"block_id": "x"}]})

		reply, card = self.messages()[-2:]
		self.assertEqual(reply["metadata"]["affectedBlocks"], [{"block_id": "x"}])
		self.assertNotIn("affectedBlocks", card["metadata"])

	def test_a_stopped_turn_says_its_held_edits_were_not_applied(self):
		self.run_turn(
			[("edit_other_page", {"page": self.other, "ops": '@abouthead2 "Our story"'})], CancelledError()
		)

		last = self.messages()[-1]
		self.assertEqual(last["metadata"]["status"], "cancelled")
		self.assertEqual(last["content"], "Cancelled. The changes I prepared for “About” were not applied.")

	def test_a_question_card_waits_until_the_held_edits_are_shown(self):
		runner = AgentRunner(
			"x", "m", "k", workspace=PageWorkspace(page_home(self.open_page)), session_id=self.session_id
		)
		hold_other_page_edit(runner.tool_context, {"page": self.other, "ops": '@abouthead2 "Our story"'})

		declined = runner.run_op({"tool_name": "present_ui", "args": {"text": "Which?"}})

		self.assertIn("FAILED: this turn prepared changes to other pages", declined)
		# still offered: a schema that comes and goes mid-turn misses the prompt cache
		self.assertNotIn("present_ui", runner.tool_context.unavailable_tools)

	def test_confirming_the_card_applies_it_and_lists_each_page(self):
		self.run_turn([("edit_other_page", {"page": self.other, "ops": '@abouthead2 "Our story"'})], "Ready.")
		card = self.messages()[-1]

		with patch("frappe.enqueue") as enqueue:
			result = confirm_pending_settings(card["id"], "apply")

		self.assertEqual(texts(self.other)["abouthead2"], "Our story")
		self.assertFalse(result["resumed"])
		enqueue.assert_not_called()
		card, outcome = self.messages()[-2:]
		self.assertEqual(card["metadata"]["results"][0]["status"], "changed")
		self.assertEqual(outcome["metadata"]["card"], card["id"])
		self.assertEqual(frappe.db.get_value("Builder AI Message", card["id"], "status"), "action_applied")

	def test_another_pages_settings_and_data_script_wait_on_the_card(self):
		self.run_turn(
			[("read_skill", {"name": "forms-and-data"})],
			[
				("set_page_settings", {"page": self.other, "page_title": "Our story"}),
				("write_page_data_script", {"page": self.other, "script": "data.title = 'Our story'"}),
			],
			"Prepared both for About; apply them below.",
		)

		page = frappe.db.get_value(
			"Builder Page", self.other, ["page_title", "page_data_script"], as_dict=True
		)
		self.assertEqual((page.page_title, page.page_data_script), ("About", None))
		card = self.messages()[-1]
		self.assertEqual(
			card["metadata"]["payload"]["pages"][0]["fields"],
			{"page_title": "Our story", "page_data_script": "data.title = 'Our story'"},
		)
		self.assertIn("Set the title to “Our story”; Set the data script", card["content"])

		with patch("frappe.enqueue"):
			confirm_pending_settings(card["id"], "apply")

		page = frappe.db.get_value(
			"Builder Page", self.other, ["page_title", "page_data_script"], as_dict=True
		)
		self.assertEqual((page.page_title, page.page_data_script), ("Our story", "data.title = 'Our story'"))

	def test_the_open_pages_settings_still_apply_at_once(self):
		self.run_turn([("set_page_settings", {"page_title": "Start"})], "Done.")

		self.assertEqual(frappe.db.get_value("Builder Page", self.open_page, "page_title"), "Start")
		self.assertNotEqual(self.messages()[-1]["metadata"].get("kind"), "page_changes")

	def test_skipping_the_card_changes_nothing_and_starts_no_turn(self):
		self.run_turn([("edit_other_page", {"page": self.other, "ops": '@abouthead2 "Our story"'})], "Ready.")

		with patch("frappe.enqueue") as enqueue:
			result = confirm_pending_settings(self.messages()[-1]["id"], "skip")

		self.assertEqual((result["status"], result["resumed"]), ("skipped", False))
		enqueue.assert_not_called()
		self.assertEqual(texts(self.other)["abouthead2"], "About us")

	def test_a_created_page_is_built_next_off_the_open_canvas(self):
		self.run_turn(
			[
				(
					"create_page",
					{"title": "Careers", "route": f"mpt-careers-{self.tag}", "brief": "Open roles"},
				)
			],
			"Shall I?",
		)

		with (
			patch("frappe.enqueue") as enqueue,
			patch("builder.ai.api.resolve_api_key", return_value="sk-key"),
		):
			result = confirm_pending_settings(self.messages()[-1]["id"], "apply")

		created = result["pages"][0]["page_id"]
		job = enqueue.call_args.kwargs
		self.assertTrue(result["resumed"])
		self.assertEqual(
			(job["workspace_args"], job["home"]),
			({"page_id": created, "next_builds": []}, page_home(self.open_page)),
		)
		self.assertIn("Open roles", job["prompt"])

	def test_a_build_turn_sends_canvas_events_to_its_own_page(self):
		new_page = make_page("Careers", f"mpt-built-{self.tag}", [heading("careerhead", "Careers")])
		runner = AgentRunner(
			"build",
			"m",
			"k",
			workspace=PageWorkspace(page_home(self.open_page), page_id=new_page),
			session_id=self.session_id,
		)
		with patch(
			"frappe.publish_realtime", lambda event, message, **kw: self.events.append((event, message))
		):
			runner.workspace.open(runner)
			self.addCleanup(runner.workspace.close, runner)
			runner.workspace.emit_to_canvas(runner, "tool_batch", operations=[])
			runner.events.emit("step", id=0)

		self.assertTrue(runner.workspace.off_screen)
		self.assertEqual(
			[(e, m["page_id"]) for e, m in self.events],
			[
				(f"ai_chat_tool_batch_page:{new_page}", new_page),
				(f"ai_chat_step_page:{self.open_page}", self.open_page),
			],
		)

	def test_a_build_turn_tells_both_editors_to_refetch(self):
		new_page = make_page("Careers", f"mpt-refetch-{self.tag}", [heading("careerhead2", "Careers")])
		runner = AgentRunner(
			"build",
			"m",
			"k",
			workspace=PageWorkspace(page_home(self.open_page), page_id=new_page),
			session_id=self.session_id,
		)
		with patch(
			"frappe.publish_realtime", lambda event, message, **kw: self.events.append((event, message))
		):
			emit_refetch(runner, "page")

		self.assertEqual(
			[e for e, _ in self.events],
			[f"ai_chat_refetch_page:{self.open_page}", f"ai_chat_refetch_page:{new_page}"],
		)
		self.assertIn("Working page: 'Careers'", PageContext(runner.workspace).open_page_text(runner))

	def test_a_build_turn_names_its_page_on_every_event_and_on_its_reply(self):
		new_page = make_page("Careers", f"mpt-tags-{self.tag}", [heading("careerhead3", "Careers")])
		runner = AgentRunner(
			"build",
			"m",
			"k",
			workspace=PageWorkspace(page_home(self.open_page), page_id=new_page),
			session_id=self.session_id,
		)
		record = lambda event, message, **kwargs: self.events.append((event, message))  # noqa: E731
		model = ScriptedModel([("edit_page", {"ops": '@careerhead3 "Join us"'})], "Built it.")
		with (
			patch.object(llm, "complete_with_tools", model),
			patch("frappe.publish_realtime", record),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		chat = [m for e, m in self.events if e.startswith("ai_chat_")]
		self.assertEqual({m.get("build_page", {}).get("page_id") for m in chat}, {new_page})
		build = self.messages()[-1]["metadata"]["buildPage"]
		self.assertEqual((build["page_id"], build["built"]), (new_page, True))

	def test_a_build_turn_hands_on_the_next_approved_page(self):
		builds = [{"page_id": self.other, "title": "About", "route": "/about", "brief": "b"}]

		with patch("builder.ai.api.queue_page_build") as queue:
			self.run_turn("Built it.", next_builds=builds)

		queue.assert_called_once_with(self.session_id, builds, "Administrator", None)

	def test_a_build_turn_with_no_reply_still_hands_on_the_next_page(self):
		builds = [{"page_id": self.other, "title": "About", "route": "/about", "brief": "b"}]

		with patch("builder.ai.api.queue_page_build") as queue:
			self.run_turn("", next_builds=builds)

		# and the turn's ticket, which this test's turn holds none of
		queue.assert_called_once_with(self.session_id, builds, "Administrator", None)

	def test_a_build_turn_that_leaves_a_card_holds_the_next_build_until_it_is_answered(self):
		builds = [{"page_id": self.other, "title": "About", "route": "/about", "brief": "b"}]

		with patch("builder.ai.api.queue_page_build") as queue:
			self.run_turn(
				[("edit_other_page", {"page": self.other, "ops": '@abouthead2 "Our story"'})],
				"Built it, and the About heading waits for your OK.",
				next_builds=builds,
			)

		queue.assert_not_called()
		card = self.messages()[-1]
		self.assertEqual(card["metadata"]["status"], "pending_action")
		with patch("builder.ai.api.queue_page_build", return_value=True) as queue:
			result = confirm_pending_settings(card["id"], "skip")
		queue.assert_called_once_with(self.session_id, builds)
		self.assertTrue(result["resumed"])

	def test_applying_a_card_builds_the_held_pages_then_the_new_ones(self):
		held = [{"page_id": self.other, "title": "About", "route": "/about", "brief": "b"}]
		route = f"mpt-jobs-{self.tag}"
		with patch("builder.ai.api.queue_page_build"):
			self.run_turn(
				[("create_page", {"title": "Jobs", "route": route, "brief": "Open roles"})],
				"Shall I?",
				next_builds=held,
			)

		with patch("builder.ai.api.queue_page_build", return_value=True) as queue:
			confirm_pending_settings(self.messages()[-1]["id"], "apply")

		builds = queue.call_args.args[1]
		self.assertEqual([b["route"] for b in builds], ["/about", f"/{route}"])

	def auto_published_edit(self) -> dict:
		"""The reply to a turn that edits the open page with auto-publish on."""
		auto_publish.set_on(True)
		self.addCleanup(auto_publish.set_on, False)
		with patch.object(BuilderPage, "enqueue_preview_image"):
			self.run_turn([("edit_page", {"ops": '@homehead2 "Hello"'})], "Done.")
		return self.messages()[-1]

	def test_with_auto_publish_a_finished_edit_goes_live(self):
		reply = self.auto_published_edit()

		page = frappe.db.get_value(
			"Builder Page", self.open_page, ["published", "draft_blocks"], as_dict=True
		)
		self.assertEqual((page.published, page.draft_blocks), (1, None))
		self.assertEqual(texts(self.open_page)["homehead2"], "Hello")
		self.assertEqual(reply["metadata"]["autoPublished"], "live")

	def test_auto_publish_leaves_a_page_taken_offline_a_draft(self):
		frappe.db.set_value("Builder Page", self.open_page, "published_at", frappe.utils.now())

		reply = self.auto_published_edit()

		self.assertEqual(frappe.db.get_value("Builder Page", self.open_page, "published"), 0)
		self.assertNotIn("autoPublished", reply["metadata"])

	def test_a_failed_auto_publish_keeps_the_edit_and_says_so(self):
		with patch.object(BuilderPage, "publish", side_effect=frappe.ValidationError("Plan limit reached")):
			reply = self.auto_published_edit()

		self.assertEqual(frappe.db.get_value("Builder Page", self.open_page, "published"), 0)
		self.assertEqual(texts(self.open_page)["homehead2"], "Hello")
		self.assertIn("publishing it failed (Plan limit reached)", reply["content"])
