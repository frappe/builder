import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai.session import AISession


def builder_page(title: str, route: str | None = None) -> str:
	return frappe.get_doc({"doctype": "Builder Page", "page_title": title, "route": route}).insert().name


class HistoryTestCase(FrappeTestCase):
	def setUp(self):
		self.page = builder_page("History Page")
		self.session = AISession.create({"page": self.page})

	def say(self, role: str, content: str, **kwargs) -> None:
		self.session.append_message(role, content, **kwargs)

	def replayed(self, **kwargs) -> list[tuple[str, str]]:
		history = AISession.get(self.session.name).build_context_messages(**kwargs)
		return [(m["role"], m["content"]) for m in history]


class TestCurrentPromptLeftOut(HistoryTestCase):
	def test_the_prompt_the_user_sent_is_left_out(self):
		self.say("user", "make it blue")
		self.say("assistant", "Made it blue.")
		self.say("user", "now red")

		self.assertEqual(
			self.replayed(prompt="now red"), [("user", "make it blue"), ("assistant", "Made it blue.")]
		)

	def test_a_turn_the_server_started_keeps_the_reply_before_it(self):
		self.say("user", "build both pages")
		self.say("assistant", "Built the first page.")

		self.assertEqual(
			self.replayed(prompt="The user approved the new page “About”. Build it now."),
			[("user", "build both pages"), ("assistant", "Built the first page.")],
		)

	def test_a_row_saved_after_the_prompt_does_not_bring_the_prompt_back(self):
		self.say("user", "make it blue")
		self.say("assistant", "Change the theme?", metadata={"status": "action_applied"})
		self.say("user", "now red")
		self.say("assistant", "Applied the theme.", message_type="status")

		self.assertEqual(
			self.replayed(prompt="now red"),
			[
				("user", "make it blue"),
				("assistant", "Change the theme?"),
				("assistant", "Applied the theme."),
			],
		)

	def test_only_the_newest_copy_of_the_prompt_is_left_out(self):
		self.say("user", "again")
		self.say("assistant", "Done once.")
		self.say("user", "again")

		self.assertEqual(self.replayed(prompt="again"), [("user", "again"), ("assistant", "Done once.")])

	def test_without_a_prompt_the_newest_row_is_left_out_as_before(self):
		self.say("user", "make it blue")
		self.say("assistant", "Made it blue.")

		self.assertEqual(self.replayed(), [("user", "make it blue")])


class TestNextStepsReplayed(HistoryTestCase):
	def test_a_reply_replays_the_next_steps_it_offered(self):
		self.say("user", "review my page")
		steps = ["Tighten the hero", "Add testimonials", "Fix the footer"]
		self.say("assistant", "Here is what I found.", metadata={"suggestions": steps})
		self.say("user", "Please do all 3")

		self.assertEqual(
			self.replayed(prompt="Please do all 3")[-1],
			(
				"assistant",
				"Here is what I found.\n\n"
				"[Next steps you offered: Tighten the hero; Add testimonials; Fix the footer]",
			),
		)

	def test_a_reply_without_next_steps_replays_as_written(self):
		self.say("user", "make it blue")
		self.say("assistant", "Made it blue.", metadata={"suggestions": []})
		self.say("user", "thanks")

		self.assertEqual(self.replayed(prompt="thanks")[-1], ("assistant", "Made it blue."))

	def test_next_steps_follow_the_addresses_a_reply_read(self):
		self.say("user", "fill the cards")
		meta = {"sources": [{"url": "https://e.com/"}], "suggestions": ["Add the rest"]}
		self.say("assistant", "Filled three cards.", metadata=meta)
		self.say("user", "go on")

		self.assertEqual(
			self.replayed(prompt="go on")[-1][1],
			"Filled three cards.\n\n[read_url answered: https://e.com/]"
			"\n\n[Next steps you offered: Add the rest]",
		)


class TestSentFromNotes(HistoryTestCase):
	def setUp(self):
		super().setUp()
		self.other = builder_page("Pricing", route="pricing")

	def send(self, content: str, page_id: str | None = None) -> None:
		from builder.ai.agent.page_changes import page_row

		self.say("user", content, metadata={"page": page_row(page_id)} if page_id else None)

	def test_the_first_message_and_a_change_of_page_say_where_they_were_sent_from(self):
		self.send("make it blue", self.page)
		self.say("assistant", "Made it blue.")
		self.send("bigger title", self.page)
		self.say("assistant", "Bigger.")
		self.send("do the same here", self.other)
		self.say("assistant", "Done.")
		self.send("thanks")

		home = f"'History Page' (/{frappe.db.get_value('Builder Page', self.page, 'route')})"
		users = [content for role, content in self.replayed(prompt="thanks") if role == "user"]
		self.assertEqual(
			users,
			[
				f"[Sent from the page {home}, id {self.page}]\nmake it blue",
				"bigger title",
				f"[The chat moved here from the page {home} to the page 'Pricing' (/pricing), "
				f"id {self.other}]\ndo the same here",
			],
		)

	def test_a_message_without_a_page_gets_no_note(self):
		self.send("hello")
		self.say("assistant", "Hi.")
		self.send("again")

		self.assertEqual(self.replayed(prompt="again"), [("user", "hello"), ("assistant", "Hi.")])

	def test_old_messages_replay_the_same_after_the_chat_moves_page(self):
		self.send("make it blue", self.page)
		self.say("assistant", "Made it blue.")
		self.send("now red", self.page)
		before = AISession.get(self.session.name).build_context_messages(prompt="now red")
		self.say("assistant", "Made it red.")

		self.session.move_to(self.other)
		self.send("do the same here", self.other)
		after = AISession.get(self.session.name).build_context_messages(prompt="do the same here")

		self.assertEqual(after[: len(before)], before)
