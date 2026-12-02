import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import api, llm
from builder.ai.agent import loop, pending
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.pending import PendingAction
from builder.ai.agent.registry import Tool, ToolRegistry
from builder.ai.agent.tools import forms
from builder.ai.agent.tools.data import request_create_doctype, request_seed_sample_data
from builder.ai.agent.tools.python import run_python
from builder.ai.page_writer import load_page_root
from builder.ai.session import AISession
from builder.ai.snapshots import revert_mark
from builder.ai.test_agent_jobs import keep
from builder.ai.test_page_changes import ScriptedModel, heading, make_page
from builder.builder.tests.hosting_hooks import hosting_hooks, no_say


def user_with_role(role: str) -> str:
	email = f"bob-pending-{frappe.scrub(role).replace('_', '-')}@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "Bob Test", "roles": [{"role": role}]}
		).insert(ignore_permissions=True)
	return email


def form_payload(doctype: str) -> dict:
	return {
		"doctype_name": doctype,
		"fields": [{"fieldname": "email", "label": "Email", "fieldtype": "Data"}],
		"form_selector": "form",
	}


def drop_doctype(doctype: str) -> None:
	# Creating a DocType commits, so the test transaction can't roll it back.
	for web_form in frappe.get_all("Web Form", {"doc_type": doctype}, pluck="name"):
		frappe.delete_doc("Web Form", web_form, force=True)
	frappe.delete_doc("DocType", doctype, force=True, ignore_missing=True)


class TestRequestConfirmation(FrappeTestCase):
	def test_persists_the_turns_steps_and_trace_on_the_card(self):
		session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": "Administrator"}).insert()
		ctx = SimpleNamespace(
			session_id=session.name,
			timeline=lambda: [{"id": 0, "kind": "tool", "tool": "generate_page", "status": "done"}],
			trace=[{"round": 0, "tools": [{"name": "generate_page", "args": "{}"}], "text": ""}],
			loop_model="openrouter/test-model",
			emit=lambda *args, **kwargs: None,
		)

		pending.request_confirmation(ctx, "create_doctype", "Create it?", {"name": "X", "fields": [1]})

		message = frappe.get_all(
			"Builder AI Message", filters={"session": session.name}, fields=["status", "metadata_json"]
		)[0]
		meta = json.loads(message.metadata_json)
		self.assertEqual(message.status, "pending_action")
		self.assertEqual(meta["steps"][0]["tool"], "generate_page")
		self.assertEqual(meta["debug"]["trace"][0]["tools"][0]["name"], "generate_page")

	def test_a_card_is_saved_without_a_mark_when_its_page_is_gone(self):
		session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": "Administrator"}).insert()
		ctx = SimpleNamespace(
			session_id=session.name,
			timeline=lambda: [],
			trace=[],
			page_id="a-deleted-page",
			revert_snapshot="snap-1",
			emit=lambda *args, **kwargs: None,
		)

		pending.request_confirmation(ctx, "set_home_page", "Make it the home page?", {"route": "x"})

		card = frappe.get_all("Builder AI Message", {"session": session.name}, ["status", "metadata_json"])[0]
		meta = json.loads(card.metadata_json)
		self.assertEqual((card.status, meta["revertSnapshot"]), ("pending_action", "snap-1"))
		self.assertNotIn("revertMark", meta)


class TestApplyPendingAction(FrappeTestCase):
	def test_a_website_manager_cannot_apply_what_desk_would_refuse(self):
		promoted = {
			"email": "bob-seeded@example.com",
			"first_name": "Seeded",
			"roles": [{"role": "System Manager"}],
		}
		for kind, payload in (
			("seed_sample_data", {"doctype": "User", "rows": [promoted]}),
			("create_doctype", {"name": "Bob Forbidden Type", "fields": [{"fieldname": "title"}]}),
			("connect_form", form_payload("Bob Forbidden Submission")),
		):
			with (
				self.subTest(kind=kind),
				self.set_user(user_with_role("Website Manager")),
				self.assertRaises(frappe.PermissionError),
			):
				pending.apply_pending_action(kind, payload)
		self.assertFalse(frappe.db.exists("User", "bob-seeded@example.com"))
		self.assertFalse(frappe.db.exists("DocType", "Bob Forbidden Type"))
		self.assertFalse(frappe.db.exists("DocType", "Bob Forbidden Submission"))

	def test_a_system_manager_can_create_seed_and_connect(self):
		suffix = frappe.generate_hash(length=6)
		doctype, form_doctype = f"Bob Seed Test {suffix}", f"Bob Connect Test {suffix}"
		self.addCleanup(drop_doctype, doctype)
		self.addCleanup(drop_doctype, form_doctype)

		with self.set_user(user_with_role("System Manager")):
			pending.apply_pending_action(
				"create_doctype", {"name": doctype, "fields": [{"fieldname": "title"}]}
			)
			pending.apply_pending_action(
				"seed_sample_data", {"doctype": doctype, "rows": [{"title": "Seeded"}]}
			)
			pending.apply_pending_action("connect_form", form_payload(form_doctype))

		self.assertTrue(frappe.db.exists(doctype, {"title": "Seeded"}))
		self.assertFalse(frappe.get_all("DocPerm", {"parent": doctype, "role": "Guest"}))
		self.assertTrue(frappe.db.exists("Web Form", {"doc_type": form_doctype}))

	def test_connect_form_will_not_wire_an_existing_doctype(self):
		with self.set_user(user_with_role("System Manager")), self.assertRaises(frappe.ValidationError):
			pending.apply_pending_action("connect_form", form_payload("User"))
		self.assertFalse(frappe.db.exists("Web Form", {"doc_type": "User", "login_required": 0}))


class TestProposals(FrappeTestCase):
	def test_a_website_manager_is_told_what_they_cannot_do(self):
		with self.set_user(user_with_role("Website Manager")):
			declined = [
				request_create_doctype(None, {"name": "Bob Visit Log", "fields": [{"fieldname": "title"}]}),
				request_seed_sample_data(None, {"doctype": "User", "rows": [{"email": "x@example.com"}]}),
				forms.request_connect_form(
					SimpleNamespace(page_id="page-x"), form_payload("Bob Visit Request")
				),
			]

		for out in declined:
			self.assertTrue(out.startswith("DECLINED") and "isn't permitted" in out, out)

	def test_reusing_what_exists_needs_no_create_permission(self):
		with self.set_user(user_with_role("Website Manager")):
			reused = request_create_doctype(
				None, {"name": "Builder Page", "fields": [{"fieldname": "title"}]}
			)
			with patch.object(forms, "connected_submission_doctype", return_value="Bob Visit Request"):
				connected = forms.request_connect_form(SimpleNamespace(page_id="page-x"), {})
			missing = forms.missing_create_permission("Builder Page")

		self.assertIn("already EXISTS", reused)
		self.assertTrue(connected.startswith("ALREADY CONNECTED"), connected)
		self.assertIsNone(missing)


class TestChatPrivacy(FrappeTestCase):
	def chat(self, user, page):
		with self.set_user(user):
			session = AISession.create({"page": page})
			return session.name, session.append_message("user", "hi")

	def test_a_website_manager_sees_only_their_own_chats(self):
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Chat privacy"}).insert().name
		manager = user_with_role("Website Manager")
		_, mine = self.chat(manager, page)
		_, theirs = self.chat(user_with_role("System Manager"), page)
		script = (
			f"m = 'Builder AI Message'\nresult = [frappe.db.get_value(m, '{mine}', 'content'), "
			f"frappe.db.get_value(m, '{theirs}', 'content'), frappe.db.exists(m, '{theirs}'), "
			f"frappe.db.count(m, {{'name': ['in', ['{mine}', '{theirs}']]}})]"
		)

		with self.set_user(manager), patch("frappe.utils.safe_exec.is_safe_exec_enabled", return_value=True):
			listed = frappe.get_list(
				"Builder AI Message", filters={"name": ["in", [mine, theirs]]}, pluck="name"
			)
			through_bob = run_python(SimpleNamespace(page_id=page), {"script": script})

		self.assertEqual(listed, [mine])
		self.assertEqual(json.loads(through_bob), ["hi", None, None, 1])

	def test_a_website_manager_cannot_write_into_a_chat(self):
		user = user_with_role("Website Manager")
		session = frappe.get_doc({"doctype": "Builder AI Session", "session_user": user}).insert()
		message = {
			"doctype": "Builder AI Message",
			"session": session.name,
			"role": "assistant",
			"content": "Apply?",
		}

		with self.set_user(user), self.assertRaises(frappe.PermissionError):
			frappe.get_doc(message).insert()

	def test_deleting_a_page_removes_every_chat_on_it(self):
		manager = user_with_role("Website Manager")
		with self.set_user(manager):
			page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Shared chat page"}).insert().name
		session, _ = self.chat(user_with_role("System Manager"), page)

		with self.set_user(manager):
			frappe.delete_doc("Builder Page", page)

		self.assertFalse(frappe.db.exists("Builder AI Session", session))


CALLS = []


def describe(ctx, args: dict):
	if not args["what"]:
		return "DECLINED: nothing to delete."
	return None if args.get("now") else PendingAction(f"Delete {args['what']}?", args)


def delete(ctx, args: dict) -> str:
	CALLS.append(args)
	return f"deleted {args['what']}"


class TestToolsThatNeedApproval(FrappeTestCase):
	"""Bob's turn shows the card from needs_approval, and Apply runs the handler once."""

	def setUp(self):
		tool = Tool(
			name="app_delete",
			side="terminal",
			description="d",
			parameters={},
			handler=delete,
			needs_approval=describe,
		)
		registry = ToolRegistry()
		registry.register(tool)
		self.turn = SimpleNamespace(registry=registry, page_changes=None, skill_missing=lambda tool: None)
		patcher = patch.object(pending, "build_default_registry", return_value=registry)
		patcher.start()
		self.addCleanup(patcher.stop)
		CALLS.clear()

	def call(self, args: dict):
		with patch.object(loop, "request_confirmation") as request:
			return AgentRunner.handle_terminal(
				self.turn, {"tool_name": "app_delete", "args": args}
			), request.call_args

	def test_bob_turn_asks_declines_or_runs_as_needs_approval_says(self):
		self.assertEqual(
			self.call({"what": "it"}), (None, ((self.turn, "app_delete", "Delete it?", {"what": "it"}),))
		)
		self.assertTrue(self.call({"what": ""})[0].startswith("DECLINED"))
		self.assertEqual(CALLS, [])
		self.assertEqual(self.call({"what": "it", "now": True}), ("deleted it", None))

	def test_apply_runs_the_handler_once(self):
		self.assertEqual(pending.apply_pending_action("app_delete", {"what": "it"}), "deleted it")
		self.assertEqual(CALLS, [{"what": "it"}])

	def test_an_unknown_kind_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			pending.apply_pending_action("not_registered", {})


class TestConfirmingACard(FrappeTestCase):
	"""A card is answered once: Apply runs its handler at most once, however often it is clicked."""

	def setUp(self):
		registry = ToolRegistry()
		registry.register(
			Tool(
				name="app_delete",
				side="terminal",
				description="d",
				parameters={},
				handler=self.delete,
				needs_approval=describe,
			)
		)
		keep(self, patch.object(pending, "build_default_registry", return_value=registry))
		keep(self, patch.object(api, "resume_after_action", return_value=False))
		self.statuses = []
		self.clicked_again = False
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Confirm"}).insert().name
		session = AISession.create({"page": page})
		self.card = session.append_message(
			"assistant",
			"Delete it?",
			message_type="clarification",
			metadata={"status": "pending_action", "kind": "app_delete", "payload": {"what": "it"}},
		)

	def delete(self, ctx, args: dict) -> str:
		self.statuses.append(frappe.db.get_value("Builder AI Message", self.card, "status"))
		if self.clicked_again:
			# a second Apply landing while this one runs
			self.clicked_again = False
			with self.assertRaisesRegex(frappe.ValidationError, "No pending action on this message"):
				api.confirm_pending_settings(self.card, "apply")
		if args.get("fail"):
			# as creating a DocType does, part-way through
			frappe.db.commit()
			raise frappe.ValidationError("could not delete")
		return f"deleted {args['what']}"

	def test_a_second_apply_while_the_first_runs_finds_the_card_answered(self):
		self.clicked_again = True

		api.confirm_pending_settings(self.card, "apply")

		self.assertFalse(self.clicked_again)
		self.assertEqual(len(self.statuses), 1)

	def test_a_second_apply_after_the_first_finds_the_card_answered(self):
		api.confirm_pending_settings(self.card, "apply")

		with self.assertRaisesRegex(frappe.ValidationError, "No pending action on this message"):
			api.confirm_pending_settings(self.card, "apply")
		self.assertEqual(len(self.statuses), 1)

	def test_the_card_is_answered_before_its_handler_runs(self):
		api.confirm_pending_settings(self.card, "apply")

		self.assertEqual(self.statuses, ["action_applied"])

	def test_the_status_is_read_under_a_row_lock(self):
		with patch.object(frappe.db, "get_value", wraps=frappe.db.get_value) as get_value:
			api.confirm_pending_settings(self.card, "apply")

		locked = [c for c in get_value.call_args_list if c.kwargs.get("for_update")]
		self.assertEqual([c.args[:3] for c in locked], [("Builder AI Message", self.card, "status")])

	def test_a_second_apply_refused_by_postgres_finds_the_card_answered(self):
		get_value = frappe.db.get_value
		refused = []

		def lose_the_race(*args, **kwargs):
			if kwargs.get("for_update") and not refused:
				# the first Apply commits its answer while this one waits for the lock
				frappe.db.set_value("Builder AI Message", self.card, "status", "action_applied")
				refused.append(True)
				raise frappe.QueryDeadlockError("could not serialize access due to concurrent update")
			return get_value(*args, **kwargs)

		with (
			patch.object(frappe.db, "get_value", side_effect=lose_the_race),
			patch.object(frappe.db, "rollback") as rollback,
			self.assertRaisesRegex(frappe.ValidationError, "No pending action on this message"),
		):
			api.confirm_pending_settings(self.card, "apply")

		rollback.assert_called_once_with()
		self.assertEqual(self.statuses, [])

	def test_a_handler_that_raises_after_a_commit_puts_the_card_back(self):
		frappe.db.set_value(
			"Builder AI Message",
			self.card,
			"metadata_json",
			json.dumps({"kind": "app_delete", "payload": {"what": "it", "fail": True}}),
		)

		# the handler's commit kept the answer: the rollback undoes nothing (and the test's
		# transaction stays open)
		with (
			patch.object(frappe.db, "commit") as commit,
			patch.object(frappe.db, "rollback") as rollback,
			self.assertRaises(frappe.ValidationError),
		):
			api.confirm_pending_settings(self.card, "apply")

		self.assertEqual(self.statuses, ["action_applied"])
		self.assertEqual(frappe.db.get_value("Builder AI Message", self.card, "status"), "pending_action")
		rollback.assert_called_once_with()
		self.assertEqual(commit.call_count, 2)


class TestCardsInATurn(FrappeTestCase):
	"""The card that ends a turn keeps what the turn's last reply would have."""

	def setUp(self):
		self.tag = frappe.generate_hash(length=6)
		self.page = make_page("Cards", f"cards-{self.tag}", [heading("cardhead", "Old")])
		self.session_id = AISession.create({"page": self.page}).name
		# every tool, whatever a hosting app on this site withholds
		keep(self, hosting_hooks(builder_allowed_agent_tools=[no_say]))

	def turn(self, *rounds, **runner_kwargs) -> AgentRunner:
		runner = AgentRunner(
			"make it new, then make it home",
			"m",
			"k",
			**{"page_id": self.page, "session_id": self.session_id, **runner_kwargs},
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

	def card(self) -> dict:
		return AISession.get(self.session_id).get_messages()[-1]

	def test_a_card_after_an_edit_keeps_the_turns_revert(self):
		runner = self.turn(
			[("edit_page", {"ops": '@cardhead "New"'}), ("set_home_page", {"route": f"cards-{self.tag}"})]
		)

		meta = self.card()["metadata"]
		self.assertEqual(meta["status"], "pending_action")
		self.assertTrue(runner.revert_snapshot)
		self.assertEqual((meta["revertSnapshot"], meta["pageId"]), (runner.revert_snapshot, self.page))
		self.assertEqual(meta["revertMark"], revert_mark(self.page, load_page_root(self.page)))

	def test_a_card_that_only_asks_has_nothing_to_revert(self):
		self.turn([("set_home_page", {"route": f"cards-{self.tag}"})])

		self.assertNotIn("revertSnapshot", self.card()["metadata"])

	def test_a_card_from_an_off_screen_build_has_no_revert_on_the_canvas(self):
		built = make_page("Built", f"cards-built-{self.tag}", [heading("builthead", "Old")])
		runner = self.turn(
			[("edit_page", {"ops": '@builthead "New"'}), ("set_home_page", {"route": f"cards-{self.tag}"})],
			open_page_id=self.page,
			page_id=built,
		)

		self.assertTrue(runner.revert_snapshot)
		self.assertNotIn("revertSnapshot", self.card()["metadata"])

	def test_the_card_says_what_the_other_calls_of_its_step_came_to(self):
		script = "result = 'api_key=\"sk-live-123456\" ' + 'x' * 400"
		with patch("frappe.utils.safe_exec.is_safe_exec_enabled", return_value=True):
			self.turn(
				[
					("run_python", {"script": script}),
					("edit_page", {"ops": '@cardhead "New"'}),
					("set_home_page", {"route": f"cards-{self.tag}"}),
					("preview_page", {}),
				]
			)

		same = self.card()["metadata"]["sameStep"]
		self.assertEqual(
			[(s["tool"], s["status"]) for s in same],
			[("run_python", "ran"), ("edit_page", "applied"), ("preview_page", "not_run")],
		)
		self.assertNotIn("sk-live-123456", same[0]["result"])
		self.assertLessEqual(len(same[0]["result"]), 200)
		self.assertNotIn("result", same[2])

	def test_a_question_after_an_edit_keeps_the_turns_revert(self):
		choices = {"kind": "choices", "options": [{"label": "Bold"}, {"label": "Calm"}]}
		runner = self.turn(
			[("edit_page", {"ops": '@cardhead "New"'}), ("present_ui", {"text": "Which?", "ui": [choices]})]
		)

		meta = self.card()["metadata"]
		self.assertEqual(meta["status"], "ui")
		self.assertEqual((meta["revertSnapshot"], meta["pageId"]), (runner.revert_snapshot, self.page))


class TestResumedTurn(FrappeTestCase):
	"""The turn after Apply hears what the card's turn did, from what the card kept."""

	def resume(self, card: dict) -> str:
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Resume"}).insert().name
		session = AISession.create({"page": page}).name
		with patch.object(api, "continue_session", return_value=True) as resume:
			api.resume_after_action(session, "Home page set to /home", card)
		return resume.call_args.args[1]

	def test_the_prompt_recaps_the_cards_turn_and_may_stop(self):
		steps = [
			{"kind": "text", "text": "Reading the site first."},
			*({"kind": "tool", "tool": "read_page", "summary": f"Read page {i}"} for i in range(14)),
			{"kind": "thinking", "text": "hmm"},
			{"kind": "text", "text": "The pages are done; now the home page."},
		]
		same = [
			{"tool": "run_python", "status": "ran", "result": "3 pages"},
			{"tool": "preview_page", "status": "not_run"},
		]

		prompt = self.resume({"kind": "set_home_page", "steps": steps, "sameStep": same})

		# the outcome is the status row history replays, not part of the prompt
		self.assertTrue(prompt.startswith("The card above was answered.\n\nBefore asking you said: "))
		self.assertNotIn("Home page set to /home", prompt)
		self.assertIn("Before asking you said: The pages are done; now the home page.", prompt)
		self.assertIn(
			"In the step that asked: run_python ran (3 pages); preview_page did not run, call it again "
			"if you still need it.",
			prompt,
		)
		self.assertIn("Read page 2; Read page 3", prompt)
		self.assertNotIn("Read page 1;", prompt)
		self.assertTrue(prompt.endswith("If it was your last step, say so in one sentence and stop."))

	def test_the_recap_is_capped_and_keeps_the_newest_steps(self):
		steps = [{"kind": "tool", "summary": f"Step {i} " + "x" * 300} for i in range(12)]

		recap = api.card_recap({"steps": steps, "sameStep": []})

		self.assertLessEqual(len(recap), api.RECAP_LIMIT)
		self.assertNotIn("Step 0 ", recap)
		self.assertTrue(recap.endswith(f"Step 11 {'x' * 300}."))

	def test_a_recap_too_long_without_its_steps_is_cut(self):
		same = [{"tool": "run_python", "status": "ran", "result": "x" * 200} for _ in range(12)]

		recap = api.card_recap({"steps": [{"kind": "tool", "summary": "Read"}], "sameStep": same})

		self.assertEqual(len(recap), api.RECAP_LIMIT)
		self.assertNotIn("Steps you took", recap)

	def test_a_card_from_before_the_recap_resumes_as_it_always_did(self):
		steps = [{"kind": "text", "text": "Now the home page."}]

		prompt = self.resume({"kind": "set_home_page", "steps": steps})

		self.assertEqual(
			prompt,
			"The card above was answered. Continue with what you were doing. Do not repeat this step.",
		)
