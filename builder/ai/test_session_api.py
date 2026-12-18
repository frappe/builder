from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import api
from builder.ai.screen import MAX_SCREEN_CONTEXT_CHARS, SCREEN_KEY, get_shared_screen, share_screen
from builder.ai.session import AISession, page_home
from builder.ai.test_turns import TurnsTestCase
from builder.builder.tests.plugin_fixtures import make_installation
from builder.utils import Block


class TestLazySessions(IntegrationTestCase):
	def setUp(self):
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Lazy Session Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()

	def page_sessions(self) -> list[str]:
		return frappe.get_all(AISession.DOCTYPE, {"home": page_home(self.page.name)}, pluck="name")

	def test_reading_a_page_without_chats_creates_nothing(self):
		result = api.get_ai_session(page_home(self.page.name), model="some/model")

		self.assertEqual(result["session_id"], "")
		self.assertEqual(result["messages"], [])
		self.assertEqual(self.page_sessions(), [])

	def test_reading_reopens_the_chat_that_was_talked_to(self):
		spoken = AISession.create({"home": page_home(self.page.name)})
		spoken.append_message("user", "make it blue")
		AISession.create({"home": page_home(self.page.name)})

		result = api.get_ai_session(page_home(self.page.name))

		self.assertEqual(result["session_id"], spoken.name)
		self.assertEqual(len(self.page_sessions()), 2)

	def test_first_message_creates_the_session(self):
		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api.ModelRegistry, "is_known_model", return_value=True),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			result = api.run("make it blue", page_home(self.page.name), model="test/model")

		session_id = result["session_id"]
		self.assertEqual(self.page_sessions(), [session_id])
		self.assertEqual(enqueue.call_args.kwargs["session_id"], session_id)
		messages = AISession.get(session_id).get_messages()
		self.assertEqual([(m["role"], m["content"]) for m in messages], [("user", "make it blue")])


class TestChatHomes(TurnsTestCase):
	"""A chat lives at a home: its page, the dashboard, or a plugin's home. Every chat of the
	user opens from any home."""

	def send(self, prompt: str, home: str, session_id: str | None = None, **kwargs):
		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api.ModelRegistry, "is_known_model", return_value=True),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			result = api.run(prompt, home, model="test/model", session_id=session_id, **kwargs)
		return result["session_id"], enqueue

	def make_page(self) -> str:
		return frappe.get_doc({"doctype": "Builder Page", "page_title": "Any Page"}).insert().name

	def test_a_dashboard_message_starts_a_chat_with_no_page(self):
		session_id, enqueue = self.send("make a blog collection", "dashboard")

		self.assertEqual(frappe.db.get_value(AISession.DOCTYPE, session_id, "home"), "dashboard")
		self.assertEqual(enqueue.call_args.kwargs["home"], "dashboard")
		self.assertEqual(api.get_ai_session("dashboard")["session_id"], session_id)
		self.assertIn(session_id, [row["name"] for row in api.list_ai_sessions()])

	def test_a_decided_card_resumes_the_dashboard_chat(self):
		chat = AISession.create({"home": "dashboard"}, "test/model")

		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			self.assertTrue(api.resume_after_action(chat.name, "Deleted 3 entries."))

		job = enqueue.call_args.kwargs
		self.assertEqual((job["home"], job["workspace_args"]), ("dashboard", None))

	def talked_to(self, home: str) -> str:
		chat = AISession.create({"home": home})
		chat.append_message("user", "hello")
		return chat.name

	def test_each_home_opens_its_own_last_chat_and_lists_every_chat(self):
		first, second = self.make_page(), self.make_page()
		make_installation("acme/blog")
		on_first, on_second, blog = (
			self.talked_to(home) for home in (page_home(first), page_home(second), "acme/blog:posts")
		)

		self.assertEqual(api.get_ai_session(page_home(first))["session_id"], on_first)
		self.assertEqual(api.get_ai_session(page_home(second))["session_id"], on_second)
		self.assertEqual(api.get_ai_session("acme/blog:posts")["session_id"], blog)
		self.assertTrue({on_first, on_second, blog} <= {row["name"] for row in api.list_ai_sessions()})

	def test_a_chat_goes_on_from_any_home_and_moves_there(self):
		first, second = self.make_page(), self.make_page()
		chat = AISession.create({"home": page_home(first)})

		self.send("make it blue", page_home(second), chat.name)
		self.assertEqual(frappe.db.get_value(AISession.DOCTYPE, chat.name, "home"), page_home(second))
		self.assertEqual(api.get_ai_session(page_home(first), session_id=chat.name)["session_id"], chat.name)

	def test_the_screen_context_goes_with_the_message_and_the_job(self):
		session_id, enqueue = self.send(
			"tidy this", page_home(self.make_page()), screen_context={"canvas_theme": "dark"}
		)

		self.assertEqual(enqueue.call_args.kwargs["screen_context"], {"canvas_theme": "dark"})
		self.assertEqual(
			AISession.latest_turn_metadata(session_id)["screen_context"], {"canvas_theme": "dark"}
		)

	def test_the_screen_is_shared_and_attached_blocks_go_to_the_pages_workspace(self):
		home = page_home(self.make_page())
		attached = [{"id": "hero", "label": "Hero"}]
		screen = {"selected_blocks": [{"id": "cta", "label": "Button"}]}
		session_id, enqueue = self.send("tidy this", home, screen_context=screen, attached_blocks=attached)

		self.assertEqual(enqueue.call_args.kwargs["workspace_args"], {"attached_blocks": attached})
		self.assertEqual(AISession.latest_turn_metadata(session_id)["attached_blocks"], attached)
		self.assertEqual(
			{key: get_shared_screen()[key] for key in ("home", "screen_context")},
			{"home": home, "screen_context": screen},
		)

	def test_a_screen_context_over_the_cap_is_refused_before_anything_is_saved(self):
		page = self.make_page()
		chats = frappe.db.count(AISession.DOCTYPE)

		with self.assertRaises(frappe.ValidationError):
			self.send(
				"tidy this", page_home(page), screen_context={"canvas_theme": "x" * MAX_SCREEN_CONTEXT_CHARS}
			)

		self.assertEqual(frappe.db.count(AISession.DOCTYPE), chats)

	def test_a_screen_is_refused_at_a_home_with_no_workspace_or_with_a_key_its_workspace_does_not_take(
		self,
	):
		frappe.cache.delete_value(SCREEN_KEY.format(user=frappe.session.user))
		page = page_home(self.make_page())
		for home, screen in (("nowhere:1", {}), (page, {"canvas_theme": "dark", "entry": "hello-world"})):
			with self.subTest(home=home), self.assertRaises(frappe.ValidationError):
				share_screen(home, screen)

		self.assertIsNone(get_shared_screen())

	def test_a_home_with_no_workspace_is_refused(self):
		make_installation("acme/off", enabled=0)
		for home in ("nowhere:1", "acme/off:1"):
			with (
				self.subTest(home=home),
				patch.dict(frappe.conf, {"developer_mode": 0}),
				self.assertRaises(frappe.ValidationError),
			):
				self.send("hi", home)

	def test_another_users_chat_never_opens(self):
		chat = AISession.create({"home": page_home(self.make_page())})
		frappe.db.set_value(AISession.DOCTYPE, chat.name, "session_user", "Guest")

		self.assertFalse(AISession.can_open(chat.name))
		self.assertNotIn(chat.name, [row["name"] for row in api.list_ai_sessions()])


class TestPluginsWritten(IntegrationTestCase):
	def setUp(self):
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Plugins Written Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()

	def test_lists_each_plugin_the_replies_wrote_once_oldest_first(self):
		session = AISession.create({"home": page_home(self.page.name)})
		session.append_message("user", "an icon picker")
		session.append_message("assistant", "Added Icons.", metadata={"plugins": ["bob/icons"]})
		session.append_message(
			"assistant", "Added Stickers.", metadata={"plugins": ["bob/stickers", "bob/icons"]}
		)

		self.assertEqual(AISession.plugins_written(session.name), ["bob/icons", "bob/stickers"])

	def test_a_chat_that_wrote_no_plugin_has_none(self):
		session = AISession.create({"home": page_home(self.page.name)})
		session.append_message("assistant", "Made the hero blue.", metadata={"operations": 2})

		self.assertEqual(AISession.plugins_written(session.name), [])
		self.assertEqual(AISession.plugins_written(None), [])


class TestMessageContent(IntegrationTestCase):
	def test_keeps_markup_in_messages_as_written(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Markup Message Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()
		session = AISession.create({"home": page_home(page.name)})
		svg = '<svg viewBox="0 0 18 18"><path d="M9 1a8 8 0 1 0 8 8"></path></svg>'
		reply = 'Use `<a target="_blank" href="mailto:security@frappe.io">` for the link.'
		session.append_message("user", f"swap in this icon {svg}")
		session.append_message("assistant", reply)

		contents = [m["content"] for m in AISession.get(session.name).get_messages()]

		self.assertEqual(contents, [f"swap in this icon {svg}", reply])


class TestReadSourcesInHistory(IntegrationTestCase):
	def test_a_later_turn_sees_the_addresses_an_earlier_one_read(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Read Sources Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()
		session = AISession.create({"home": page_home(page.name)})
		session.append_message("user", "make it blue")
		session.append_message("assistant", "Made it blue.")
		session.append_message("user", "fill the cards from eventyay")
		sources = [
			{"url": "https://e.com/api/speakers/", "fields": ["fullname", "avatar_url"]},
			{"url": "https://e.com/"},
		]
		session.append_message("assistant", "Filled three cards.", metadata={"sources": sources})
		session.append_message("user", "now all of them")

		replies = [
			m["content"]
			for m in AISession.get(session.name).build_context_messages()
			if m["role"] == "assistant"
		]

		read = "[read_url answered: https://e.com/api/speakers/ fields=fullname,avatar_url; https://e.com/]"
		self.assertEqual(replies, ["Made it blue.", f"Filled three cards.\n\n{read}"])


class TestUnansweredTurnsInHistory(IntegrationTestCase):
	def history(self, *rows) -> list[dict]:
		session = AISession.create({"home": "dashboard"})
		for role, content, status in rows:
			session.append_message(role, content, metadata={"status": status} if status else None)
		session.append_message("user", "hello? did that work?")  # the current turn's, left out
		return AISession.get(session.name).build_context_messages()

	def test_a_message_whose_turn_failed_says_it_got_no_reply(self):
		history = self.history(
			("user", "make the hero blue", None),
			("assistant", "Something went wrong while building your changes.", "error"),
		)

		self.assertEqual(
			history,
			[
				{
					"role": "user",
					"content": "make the hero blue\n\n[This message got no reply: the turn failed.]",
				}
			],
		)

	def test_a_stopped_turn_says_the_user_stopped_it(self):
		history = self.history(("user", "make the hero blue", None), ("assistant", "Cancelled.", "cancelled"))

		self.assertTrue(
			history[0]["content"].endswith("[This message got no reply: the user stopped the turn.]")
		)

	def test_a_message_answered_after_a_mid_turn_note_gets_no_note(self):
		history = self.history(
			("user", "make the hero blue", None),
			("user", "a darker blue", None),
			("assistant", "Made it navy.", "complete"),
		)

		self.assertEqual(
			[m["content"] for m in history], ["make the hero blue", "a darker blue", "Made it navy."]
		)
