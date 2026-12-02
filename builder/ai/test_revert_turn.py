"""Reverting an AI turn (restore_snapshot on its pre-turn "AI" snapshot) puts the page's draft back. The live
page runs the page's client scripts and data script as they are, so a revert puts those back only while the
turn's work is not live: once Bob published it (publish_page) or someone did after the turn, the live page keeps
the turn's blocks until the restored draft is published, and it keeps the scripts those blocks rely on."""

import glob
import json
import os
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import get_files_path

from builder.ai import api, llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.page_writer import load_page_root
from builder.ai.session import AISession
from builder.ai.snapshots import capture_page_state, save_revert_snapshot
from builder.ai.test_agent_jobs import keep
from builder.ai.test_page_changes import ScriptedModel
from builder.builder.tests.hosting_hooks import hosting_hooks, no_say, without_save_hooks

KEPT_LIVE = "This AI edit was already published"


def tree(*texts: str) -> str:
	children = [
		{"blockId": f"text{i}", "element": "h1", "innerHTML": text, "baseStyles": {}}
		for i, text in enumerate(texts)
	]
	return json.dumps(
		[{"blockId": "root", "element": "div", "originalElement": "body", "children": children}]
	)


class TestRevertTurn(FrappeTestCase):
	def setUp(self):
		super().setUp()
		# Builder's own revert, whatever an installed host refuses on save (frappe.page's own site refuses
		# client scripts and data scripts outright)
		self.enterContext(without_save_hooks())
		self.tag = frappe.generate_hash(length=6)
		self.before = self.script("show('before')")
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Revert",
				"route": f"revert-{self.tag}",
				"draft_blocks": tree("Old"),
				"page_data_script": "data.plans = ['old']",
				"client_scripts": [{"builder_script": self.before}],
			}
		).insert()

	def script(self, content: str) -> str:
		name = f"revert-{self.tag}-{frappe.generate_hash(length=4)}"
		self.addCleanup(remove_script_files, name)
		doc = {
			"doctype": "Builder Client Script",
			"name": name,
			"script_type": "JavaScript",
			"script": content,
		}
		return frappe.get_doc(doc).insert().name

	def run_turn(self) -> str:
		"""A turn as Bob's: the pre-turn state saved as it first writes, then a new section, a script it
		relies on, an edited script and a new data script"""
		snapshot = save_revert_snapshot(self.page.name, capture_page_state(self.page.name))
		page = frappe.get_doc("Builder Page", self.page.name)
		page.draft_blocks = tree("Old", "New section")
		page.page_data_script = "data.plans = ['new']"
		page.append("client_scripts", {"builder_script": self.script("reveal()")})
		page.save()
		edited = frappe.get_doc("Builder Client Script", self.before)
		edited.script = "show('after')"
		edited.save()
		return snapshot

	def publish_page(self) -> str:
		with hosting_hooks(builder_allowed_agent_tools=[]):
			runner = AgentRunner("publish it", model="m", api_key="k", page_id=self.page.name)
		return runner.run_handler(
			runner.registry.get("publish_page"), {"tool_name": "publish_page", "args": {}}
		)

	def revert(self, snapshot: str) -> tuple:
		result = frappe.get_doc("Builder Page", self.page.name).restore_snapshot(snapshot)
		page = frappe.get_doc("Builder Page", self.page.name)
		scripts = [row.builder_script for row in page.client_scripts]
		before = frappe.db.get_value("Builder Client Script", self.before, "script")
		return result, page, scripts, before

	def test_a_turn_bob_published_keeps_its_scripts_and_only_the_draft_goes_back(self):
		self.page.publish()
		snapshot = self.run_turn()
		self.assertEqual(self.publish_page(), f"Published Revert (/revert-{self.tag}).")

		result, page, scripts, before = self.revert(snapshot)

		self.assertIn("New section", page.blocks)
		self.assertNotIn("New section", page.draft_blocks)
		self.assertEqual(len(scripts), 2)
		self.assertEqual(before, "show('after')")
		self.assertEqual(page.page_data_script, "data.plans = ['new']")
		self.assertTrue(any(warning.startswith(KEPT_LIVE) for warning in result["warnings"]))

	def test_a_turn_staged_after_it_keeps_its_scripts_too(self):
		snapshot = self.run_turn()
		frappe.get_doc("Builder Page", self.page.name).publish_to_staging()

		result, page, scripts, before = self.revert(snapshot)

		self.assertIn("New section", page.blocks)
		self.assertEqual(len(scripts), 2)
		self.assertEqual(before, "show('after')")
		self.assertTrue(any(warning.startswith(KEPT_LIVE) for warning in result["warnings"]))

	def test_a_turn_nobody_published_puts_the_scripts_back_with_the_draft(self):
		"""The page was live before the turn, and the turn's work never went there"""
		self.page.publish()
		snapshot = self.run_turn()

		result, page, scripts, before = self.revert(snapshot)

		self.assertNotIn("New section", page.blocks)
		self.assertNotIn("New section", page.draft_blocks)
		self.assertEqual(scripts, [self.before])
		self.assertEqual(before, "show('before')")
		self.assertEqual(page.page_data_script, "data.plans = ['old']")
		self.assertFalse(any(warning.startswith(KEPT_LIVE) for warning in result["warnings"]))


class TestRevertAfterACard(FrappeTestCase):
	"""The turn after Apply shares the card's snapshot while the page is as the card left it, so
	reverting its reply undoes the whole turn the revert cuts from the chat."""

	def setUp(self):
		super().setUp()
		keep(self, without_save_hooks())
		# every tool, whatever a hosting app on this site withholds
		keep(self, hosting_hooks(builder_allowed_agent_tools=[no_say]))
		self.tag = frappe.generate_hash(length=6)
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Card revert",
				"route": f"card-revert-{self.tag}",
				"draft_blocks": tree("Old"),
			}
		).insert()
		self.session = AISession.create({"page": self.page.name})
		self.session.append_message("user", "Make it new, then make it the home page")

	def turn(self, *rounds, **runner_kwargs) -> AgentRunner:
		runner = AgentRunner(
			"x", "m", "k", page_id=self.page.name, session_id=self.session.name, **runner_kwargs
		)
		with (
			patch.object(llm, "complete_with_tools", ScriptedModel(*rounds)),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
			# rounds stay in the test's transaction
			patch.object(AgentRunner, "checkpoint"),
		):
			runner.run()
		return runner

	def ask_then_apply(self, asked_since: str = "") -> tuple[dict, dict]:
		"""A turn edits the page and asks for the home page; Apply queues the next turn. Returns the
		card and the queued turn's kwargs. `asked_since` is a prompt the user sent before Apply."""
		self.turn([("edit_page", {"ops": '@text0 "New"'}), ("set_home_page", {"route": "x"})])
		card = self.session.get_messages()[-1]
		if asked_since:
			self.session.append_message("user", asked_since)
		with (
			patch("builder.ai.agent.pending.apply_pending_action", return_value="Home page set."),
			patch.object(api, "continue_session", return_value=True) as resume,
		):
			api.confirm_pending_settings(card["id"], "apply")
		return card, resume.call_args.kwargs

	def carry_on(self, job: dict) -> AgentRunner:
		inherit = {"inherit_revert": job["inherit_revert"]} if "inherit_revert" in job else {}
		return self.turn([("edit_page", {"ops": '@text0 "Newer"'})], "Done.", **inherit)

	def ai_snapshots(self) -> list[str]:
		return frappe.get_all(
			"Builder Snapshot", {"reference_name": self.page.name, "snapshot_type": "AI"}, pluck="name"
		)

	def test_the_next_turn_shares_the_cards_snapshot(self):
		card, job = self.ask_then_apply()

		runner = self.carry_on(job)

		snapshot = card["metadata"]["revertSnapshot"]
		self.assertEqual(job["inherit_revert"]["snapshot"], snapshot)
		self.assertEqual(runner.revert_snapshot, snapshot)
		self.assertEqual(self.ai_snapshots(), [snapshot])
		self.assertEqual(self.session.get_messages()[-1]["metadata"]["revertSnapshot"], snapshot)

	def test_reverting_the_next_reply_puts_back_the_page_from_before_the_card(self):
		_, job = self.ask_then_apply()
		self.carry_on(job)
		reply = self.session.get_messages()[-1]

		api.revert_to_message(self.session.name, reply["id"])
		frappe.get_doc("Builder Page", self.page.name).restore_snapshot(reply["metadata"]["revertSnapshot"])

		self.assertEqual(self.session.get_messages(), [])
		self.assertEqual(load_page_root(self.page.name)["children"][0]["innerHTML"], "Old")

	def test_a_script_linked_since_the_card_keeps_the_turns_apart(self):
		card, job = self.ask_then_apply()
		# as connect_form's Apply does
		script = frappe.get_doc(
			{
				"doctype": "Builder Client Script",
				"name": f"card-revert-{self.tag}",
				"script_type": "JavaScript",
				"script": "save()",
			}
		).insert()
		self.addCleanup(remove_script_files, script.name)
		page = frappe.get_doc("Builder Page", self.page.name)
		page.append("client_scripts", {"builder_script": script.name})
		page.save()

		runner = self.carry_on(job)

		self.assertTrue(runner.revert_snapshot)
		self.assertNotEqual(runner.revert_snapshot, card["metadata"]["revertSnapshot"])
		self.assertEqual(len(self.ai_snapshots()), 2)

	def assert_takes_its_own_snapshot(self, since_the_card) -> None:
		card, job = self.ask_then_apply()
		since_the_card(job)

		runner = self.carry_on(job)

		self.assertTrue(runner.revert_snapshot)
		self.assertNotEqual(runner.revert_snapshot, card["metadata"]["revertSnapshot"])

	def test_a_users_edit_since_the_card_keeps_the_turns_apart(self):
		self.assert_takes_its_own_snapshot(
			lambda job: frappe.db.set_value("Builder Page", self.page.name, "draft_blocks", tree("Mine"))
		)

	def test_a_data_script_changed_since_the_card_keeps_the_turns_apart(self):
		self.assert_takes_its_own_snapshot(
			lambda job: frappe.db.set_value("Builder Page", self.page.name, "page_data_script", "data.x = 1")
		)

	def test_a_pruned_card_snapshot_is_not_shared(self):
		self.assert_takes_its_own_snapshot(
			lambda job: frappe.delete_doc("Builder Snapshot", job["inherit_revert"]["snapshot"], force=True)
		)

	def test_a_card_from_another_page_is_not_shared(self):
		self.assert_takes_its_own_snapshot(lambda job: job["inherit_revert"].update(page_id="another-page"))

	def test_a_card_applied_after_a_newer_prompt_is_not_shared(self):
		card, job = self.ask_then_apply(asked_since="What does the home page do?")

		self.assertNotIn("inherit_revert", job)
		self.assertNotEqual(self.carry_on(job).revert_snapshot, card["metadata"]["revertSnapshot"])

	def test_a_turn_queued_without_the_card_takes_its_own_snapshot(self):
		card, _ = self.ask_then_apply()

		runner = self.carry_on({})

		self.assertNotEqual(runner.revert_snapshot, card["metadata"]["revertSnapshot"])


def remove_script_files(name: str) -> None:
	for path in glob.glob(get_files_path(f"page_scripts/{name}-*")):
		os.remove(path)
