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

	def user_sessions(self) -> list[str]:
		return frappe.get_all(AISession.DOCTYPE, {"session_user": frappe.session.user}, pluck="name")

	def test_reading_with_no_chats_creates_nothing(self):
		frappe.db.delete(AISession.DOCTYPE, {"session_user": frappe.session.user})

		result = api.get_ai_session(model="some/model")

		self.assertEqual(result["session_id"], "")
		self.assertEqual(result["messages"], [])
		self.assertEqual(self.user_sessions(), [])

	def test_reading_reopens_the_chat_that_was_talked_to(self):
		spoken = AISession.create()
		spoken.append_message("user", "make it blue")
		AISession.create()

		self.assertEqual(api.get_ai_session()["session_id"], spoken.name)

	def test_first_message_creates_the_session(self):
		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api.ModelRegistry, "is_known_model", return_value=True),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			result = api.run("make it blue", {"home": page_home(self.page.name)}, model="test/model")

		session_id = result["session_id"]
		self.assertIn(session_id, self.user_sessions())
		self.assertEqual(enqueue.call_args.kwargs["session_id"], session_id)
		messages = AISession.get(session_id).get_messages()
		self.assertEqual([(m["role"], m["content"]) for m in messages], [("user", "make it blue")])


class TestGlobalChats(TurnsTestCase):
	"""A chat has no home: it goes on from wherever the user is, and each turn runs at the home
	the user sent it from: a page, the dashboard, or a plugin's home."""

	def send(self, prompt: str, home: str, session_id: str | None = None, **kwargs):
		screen = {"home": home, **kwargs.pop("screen_context", {})}
		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api.ModelRegistry, "is_known_model", return_value=True),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			result = api.run(prompt, screen, model="test/model", session_id=session_id, **kwargs)
		return result["session_id"], enqueue

	def make_page(self) -> str:
		return frappe.get_doc({"doctype": "Builder Page", "page_title": "Any Page"}).insert().name

	def test_a_dashboard_message_starts_a_chat_with_no_page(self):
		session_id, enqueue = self.send("make a blog collection", "dashboard")

		self.assertEqual(AISession.latest_turn_metadata(session_id)["screen_context"], {"home": "dashboard"})
		self.assertEqual(enqueue.call_args.kwargs["screen_context"], {"home": "dashboard"})
		self.assertEqual(api.get_ai_session()["session_id"], session_id)
		self.assertIn(session_id, [row["name"] for row in api.list_ai_sessions()])

	def test_a_decided_card_resumes_at_the_home_of_the_latest_message(self):
		chat = AISession.create("test/model")
		page = page_home(self.make_page())
		for messages, home in (((), "dashboard"), (({"screen_context": {"home": page}},), page)):
			for metadata in messages:
				chat.append_message("user", "delete the drafts", metadata=metadata)
			with (
				self.subTest(home=home),
				patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
				patch.object(api, "resolve_api_key", return_value="key"),
				patch.object(api.frappe, "enqueue") as enqueue,
			):
				self.assertTrue(api.resume_after_action(chat.name, "Deleted 3 entries."))
				job = enqueue.call_args.kwargs
				self.assertEqual((job["screen_context"], job["workspace_args"]), ({"home": home}, None))

	def talked_to(self) -> str:
		chat = AISession.create()
		chat.append_message("user", "hello")
		return chat.name

	def test_the_panel_opens_the_last_chat_anywhere_and_lists_every_chat(self):
		older, newer = self.talked_to(), self.talked_to()
		a_minute_ago = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-1)
		frappe.db.set_value(AISession.DOCTYPE, older, "last_interaction_on", a_minute_ago)

		self.assertEqual(api.get_ai_session()["session_id"], newer)
		self.assertEqual(api.get_ai_session(session_id=older)["session_id"], older)
		self.assertTrue({older, newer} <= {row["name"] for row in api.list_ai_sessions()})

	def test_a_chat_goes_on_from_any_home_and_each_message_keeps_its_own(self):
		first, second = page_home(self.make_page()), page_home(self.make_page())
		chat = AISession.create()

		for home in (first, second):
			self.send("make it blue", home, chat.name)
			self.assertEqual(AISession.latest_turn_metadata(chat.name)["screen_context"]["home"], home)

	def test_the_screen_context_goes_with_the_message_and_the_job(self):
		home = page_home(self.make_page())
		session_id, enqueue = self.send("tidy this", home, screen_context={"canvas_theme": "dark"})

		sent = {"home": home, "canvas_theme": "dark"}
		self.assertEqual(enqueue.call_args.kwargs["screen_context"], sent)
		self.assertEqual(AISession.latest_turn_metadata(session_id)["screen_context"], sent)

	def test_the_screen_is_shared_and_attached_blocks_go_to_the_pages_workspace(self):
		home = page_home(self.make_page())
		attached = [{"id": "hero", "label": "Hero"}]
		screen = {"selected_blocks": [{"id": "cta", "label": "Button"}]}
		session_id, enqueue = self.send("tidy this", home, screen_context=screen, attached_blocks=attached)

		self.assertEqual(enqueue.call_args.kwargs["workspace_args"], {"attached_blocks": attached})
		self.assertEqual(AISession.latest_turn_metadata(session_id)["attached_blocks"], attached)
		self.assertEqual(get_shared_screen()["screen_context"], {"home": home, **screen})

	def test_a_screen_context_over_the_cap_is_refused_before_anything_is_saved(self):
		page = self.make_page()
		chats = frappe.db.count(AISession.DOCTYPE)

		with self.assertRaises(frappe.ValidationError):
			self.send(
				"tidy this", page_home(page), screen_context={"canvas_theme": "x" * MAX_SCREEN_CONTEXT_CHARS}
			)

		self.assertEqual(frappe.db.count(AISession.DOCTYPE), chats)

	def test_a_screen_is_refused_at_an_unknown_home_or_with_a_key_it_does_not_take(self):
		frappe.cache.delete_value(SCREEN_KEY.format(user=frappe.session.user))
		page = page_home(self.make_page())
		for home, screen in (("nowhere:1", {}), (page, {"canvas_theme": "dark", "entry": "hello-world"})):
			with self.subTest(home=home), self.assertRaises(frappe.ValidationError):
				share_screen({"home": home, **screen})

		self.assertIsNone(get_shared_screen())

	def test_an_unknown_home_is_refused(self):
		make_installation("acme/off", enabled=0)
		for home in ("nowhere:1", "acme/off:1"):
			with (
				self.subTest(home=home),
				patch.dict(frappe.conf, {"developer_mode": 0}),
				self.assertRaises(frappe.ValidationError),
			):
				self.send("hi", home)

	def test_another_users_chat_never_opens(self):
		chat = AISession.create()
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
		session = AISession.create()
		session.append_message("user", "an icon picker")
		session.append_message("assistant", "Added Icons.", metadata={"plugins": ["bob/icons"]})
		session.append_message(
			"assistant", "Added Stickers.", metadata={"plugins": ["bob/stickers", "bob/icons"]}
		)

		self.assertEqual(AISession.plugins_written(session.name), ["bob/icons", "bob/stickers"])

	def test_a_chat_that_wrote_no_plugin_has_none(self):
		session = AISession.create()
		session.append_message("assistant", "Made the hero blue.", metadata={"operations": 2})

		self.assertEqual(AISession.plugins_written(session.name), [])
		self.assertEqual(AISession.plugins_written(None), [])


class TestMessageContent(IntegrationTestCase):
	def test_keeps_markup_in_messages_as_written(self):
		session = AISession.create()
		svg = '<svg viewBox="0 0 18 18"><path d="M9 1a8 8 0 1 0 8 8"></path></svg>'
		reply = 'Use `<a target="_blank" href="mailto:security@frappe.io">` for the link.'
		session.append_message("user", f"swap in this icon {svg}")
		session.append_message("assistant", reply)

		contents = [m["content"] for m in AISession.get(session.name).get_messages()]

		self.assertEqual(contents, [f"swap in this icon {svg}", reply])


class TestReadSourcesInHistory(IntegrationTestCase):
	def test_a_later_turn_sees_the_addresses_an_earlier_one_read(self):
		session = AISession.create()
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


class TestSentFromInHistory(IntegrationTestCase):
	def test_a_message_names_its_page_when_the_user_moved_there(self):
		session = AISession.create()
		about = {"page_id": "page-about", "title": "About", "route": "about"}
		home = {"page_id": "page-home", "title": "Home", "route": "home"}
		for text, page in (
			("make it blue", about),
			("bigger", about),
			("here too", home),
			("all pages", None),
		):
			session.append_message("user", text, metadata={"page": page} if page else None)
			session.append_message("assistant", "Done.")

		sent = [
			m["content"] for m in AISession.get(session.name).build_context_messages() if m["role"] == "user"
		]

		# it hangs on the history alone, so a turn on another page keeps the prompt cache
		self.assertEqual(
			sent,
			[
				"[Sent from the page 'About' (about), id page-about]\nmake it blue",
				"bigger",
				"[Sent from the page 'Home' (home), id page-home]\nhere too",
				"all pages",
			],
		)
