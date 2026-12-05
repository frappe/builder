from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai import api
from builder.ai.session import AISession
from builder.utils import Block


class TestLazySessions(FrappeTestCase):
	def setUp(self):
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Lazy Session Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()

	def page_sessions(self) -> list[str]:
		return frappe.get_all(AISession.DOCTYPE, {"page": self.page.name}, pluck="name")

	def test_reading_a_page_without_chats_creates_nothing(self):
		result = api.get_ai_session(self.page.name, model="some/model")

		self.assertEqual(result["session_id"], "")
		self.assertEqual(result["messages"], [])
		self.assertEqual(self.page_sessions(), [])

	def test_reading_reopens_the_chat_that_was_talked_to(self):
		spoken = AISession.create({"page": self.page.name})
		spoken.append_message("user", "make it blue")
		AISession.create({"page": self.page.name})

		result = api.get_ai_session(self.page.name)

		self.assertEqual(result["session_id"], spoken.name)
		self.assertEqual(len(self.page_sessions()), 2)

	def test_first_message_creates_the_session(self):
		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api.ModelRegistry, "is_known_model", return_value=True),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			result = api.run("make it blue", self.page.name, model="test/model")

		session_id = result["session_id"]
		self.assertEqual(self.page_sessions(), [session_id])
		self.assertEqual(enqueue.call_args.kwargs["session_id"], session_id)
		messages = AISession.get(session_id).get_messages()
		self.assertEqual([(m["role"], m["content"]) for m in messages], [("user", "make it blue")])


class TestDashboardChats(FrappeTestCase):
	"""A chat with no page lives in the dashboard."""

	def send(self, prompt: str, page_id: str | None = None, session_id: str | None = None):
		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api.ModelRegistry, "is_known_model", return_value=True),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			result = api.run(prompt, page_id, model="test/model", session_id=session_id)
		return result["session_id"], enqueue

	def make_page(self) -> str:
		return frappe.get_doc({"doctype": "Builder Page", "page_title": "Any Page"}).insert().name

	def test_a_dashboard_message_starts_a_chat_with_no_page(self):
		session_id, enqueue = self.send("make a blog collection")

		self.assertFalse(frappe.db.get_value(AISession.DOCTYPE, session_id, "page"))
		self.assertEqual(
			(enqueue.call_args.kwargs["page_id"], enqueue.call_args.kwargs["in_dashboard"]), (None, True)
		)
		self.assertEqual(api.get_ai_session()["session_id"], session_id)
		self.assertIn(session_id, [row["name"] for row in api.list_page_ai_sessions()])

	def test_dashboard_and_page_chats_stay_apart(self):
		page = self.make_page()
		on_page = AISession.create({"page": page})
		in_dashboard = AISession.create({"page": None})

		self.assertNotIn(on_page.name, [row["name"] for row in api.list_page_ai_sessions()])
		self.assertNotIn(in_dashboard.name, [row["name"] for row in api.list_page_ai_sessions(page)])
		self.assertFalse(AISession.can_open(on_page.name, None))
		self.assertFalse(AISession.can_open(in_dashboard.name, page))

	def test_a_chat_that_worked_on_a_page_goes_on_there(self):
		page = self.make_page()
		chat = AISession.create({"page": None})
		chat.add_pages(page)

		self.send("make it blue", page, chat.name)

		self.assertEqual(frappe.db.get_value(AISession.DOCTYPE, chat.name, "page"), page)
		with self.assertRaises(frappe.ValidationError):
			self.send("and the next one", None, chat.name)

	def test_another_users_chat_never_opens(self):
		chat = AISession.create({"page": None})
		frappe.db.set_value(AISession.DOCTYPE, chat.name, "session_user", "Guest")

		self.assertFalse(AISession.can_open(chat.name, None))
		self.assertNotIn(chat.name, [row["name"] for row in api.list_page_ai_sessions()])

	def test_a_decided_card_resumes_the_dashboard_chat(self):
		chat = AISession.create({"page": None}, "test/model")

		with (
			patch.object(api.ModelRegistry, "get_default", return_value="test/model"),
			patch.object(api, "resolve_api_key", return_value="key"),
			patch.object(api.frappe, "enqueue") as enqueue,
		):
			self.assertTrue(api.resume_after_action(chat.name, "Deleted 3 entries."))

		job = enqueue.call_args.kwargs
		self.assertEqual((job["page_id"], job["in_dashboard"]), (None, True))


class TestPluginsWritten(FrappeTestCase):
	def setUp(self):
		self.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Plugins Written Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()

	def test_lists_each_plugin_the_replies_wrote_once_oldest_first(self):
		session = AISession.create({"page": self.page.name})
		session.append_message("user", "an icon picker")
		session.append_message("assistant", "Added Icons.", metadata={"plugins": ["bob/icons"]})
		session.append_message(
			"assistant", "Added Stickers.", metadata={"plugins": ["bob/stickers", "bob/icons"]}
		)

		self.assertEqual(AISession.plugins_written(session.name), ["bob/icons", "bob/stickers"])

	def test_a_chat_that_wrote_no_plugin_has_none(self):
		session = AISession.create({"page": self.page.name})
		session.append_message("assistant", "Made the hero blue.", metadata={"operations": 2})

		self.assertEqual(AISession.plugins_written(session.name), [])
		self.assertEqual(AISession.plugins_written(None), [])


class TestMessageContent(FrappeTestCase):
	def test_keeps_markup_in_messages_as_written(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Markup Message Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()
		session = AISession.create({"page": page.name})
		svg = '<svg viewBox="0 0 18 18"><path d="M9 1a8 8 0 1 0 8 8"></path></svg>'
		reply = 'Use `<a target="_blank" href="mailto:security@frappe.io">` for the link.'
		session.append_message("user", f"swap in this icon {svg}")
		session.append_message("assistant", reply)

		contents = [m["content"] for m in AISession.get(session.name).get_messages()]

		self.assertEqual(contents, [f"swap in this icon {svg}", reply])


class TestReadSourcesInHistory(FrappeTestCase):
	def test_a_later_turn_sees_the_addresses_an_earlier_one_read(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Read Sources Page",
				"draft_blocks": Block(element="div", originalElement="body").as_json(wrap_in_array=True),
			}
		).insert()
		session = AISession.create({"page": page.name})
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
