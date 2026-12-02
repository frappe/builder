from itertools import pairwise
from unittest.mock import patch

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

	def test_an_older_reply_keeps_its_next_steps_after_a_newer_one(self):
		self.say("user", "review my page")
		self.say("assistant", "Here is what I found.", metadata={"suggestions": ["Tighten the hero"]})
		self.say("user", "what about the footer")
		self.say("assistant", "It is fine.", metadata={"suggestions": ["Add a newsletter"]})
		self.say("user", "do the first one")

		replayed = self.replayed(prompt="do the first one")
		replies = [content for role, content in replayed if role == "assistant"]
		self.assertEqual(
			replies,
			[
				"Here is what I found.\n\n[Next steps you offered: Tighten the hero]",
				"It is fine.\n\n[Next steps you offered: Add a newsletter]",
			],
		)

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

	def test_a_message_without_a_page_between_two_on_one_page_adds_no_note(self):
		self.send("make it blue", self.page)
		self.say("assistant", "Made it blue.")
		self.send("and the footer too")  # a note read_notes saved mid-turn keeps no page
		self.send("bigger title", self.page)
		self.say("assistant", "Bigger.")
		self.send("thanks")

		users = [content for role, content in self.replayed(prompt="thanks") if role == "user"]
		self.assertEqual(users[1:], ["and the footer too", "bigger title"])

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


class TestWholeChatReplayed(HistoryTestCase):
	def chat(self, exchanges: int, size: int = 10) -> None:
		for n in range(exchanges):
			self.say("user", f"ask {n} " + "u" * size)
			self.say("assistant", f"reply {n} " + "a" * size)

	def test_a_long_chat_replays_every_prior_row_in_order(self):
		self.chat(20)
		self.say("user", "next")

		replayed = self.replayed(prompt="next")
		self.assertEqual(len(replayed), 40)
		self.assertTrue(replayed[0][1].startswith("ask 0 "))
		self.assertTrue(replayed[-1][1].startswith("reply 19 "))

	def test_an_early_rows_sources_and_plan_still_reach_the_model(self):
		self.say("user", "plan a cafe page")
		plan = {"status": "plan_summary", "sections": ["Hero", "Menu"], "palette": "warm"}
		self.say("assistant", "A cafe page.", metadata=plan)
		self.say("user", "use their site")
		self.say("assistant", "Read it.", metadata={"sources": [{"url": "https://cafe.example/"}]})
		self.chat(18)
		self.say("user", "next")

		replies = [content for role, content in self.replayed(prompt="next") if role == "assistant"]
		self.assertEqual(replies[0], "A cafe page.\nSections:\n- Hero\n- Menu\nPalette: warm")
		self.assertEqual(replies[1], "Read it.\n\n[read_url answered: https://cafe.example/]")

	def test_rows_of_a_turn_that_did_not_finish_are_skipped(self):
		self.say("user", "make it blue")
		for status in ("running", "error", "cancelled"):
			self.say("assistant", f"turn {status}", metadata={"status": status})
		self.say("assistant", "Made it blue.")
		self.say("user", "next")

		self.assertEqual(
			self.replayed(prompt="next"), [("user", "make it blue"), ("assistant", "Made it blue.")]
		)

	def test_the_next_turn_replays_the_same_messages_before_its_new_ones(self):
		self.chat(8)
		self.say("user", "next")
		before = AISession.get(self.session.name).build_context_messages(prompt="next")
		self.say("assistant", "Done next.")
		self.say("user", "and then")

		after = AISession.get(self.session.name).build_context_messages(prompt="and then")
		self.assertEqual(after[: len(before)], before)
		self.assertEqual(len(after), len(before) + 2)

	def test_page_generation_replays_the_newest_rows(self):
		self.chat(20)
		self.say("user", "next")

		replayed = self.replayed(prompt="next", newest_rows=AISession.CONTEXT_WINDOW)
		self.assertEqual(len(replayed), 10)
		self.assertTrue(replayed[0][1].startswith("ask 15 "))
		self.assertTrue(replayed[-1][1].startswith("reply 19 "))

	def test_a_budget_of_nothing_restores_the_ten_row_window(self):
		self.chat(20)
		self.say("user", "next")

		with patch.dict(frappe.conf, {"builder_ai_history_chars": 0}):
			replayed = self.replayed(prompt="next")
		self.assertEqual([content[:7] for _, content in replayed[:2]], ["ask 15 ", "reply 1"])
		self.assertEqual(len(replayed), 10)


class TestHistoryBudget(HistoryTestCase):
	BUDGET = 1000  # an exchange is 220 characters, so a half budget holds about two

	def setUp(self):
		super().setUp()
		# not enterContext, which needs Python 3.11
		budget = patch.dict(frappe.conf, {"builder_ai_history_chars": self.BUDGET})
		budget.start()
		self.addCleanup(budget.stop)
		self.asked = 0

	def exchange(self) -> None:
		self.say("user", f"ask {self.asked} " + "u" * 100)
		self.say("assistant", f"reply {self.asked} " + "a" * 100)
		self.asked += 1

	def history(self) -> list[dict]:
		self.say("user", "next")
		history = AISession.get(self.session.name).build_context_messages(prompt="next")
		frappe.db.delete(AISession.MESSAGE_DOCTYPE, {"session": self.session.name, "content": "next"})
		return history

	def test_a_chat_within_the_budget_is_not_cut(self):
		for _ in range(4):
			self.exchange()

		self.assertTrue(self.history()[0]["content"].startswith("ask 0 "))

	def test_past_the_budget_history_says_what_it_left_out_and_opens_on_a_user_row(self):
		for _ in range(10):
			self.exchange()

		history = self.history()
		left_out = int(history[0]["content"].split()[0].strip("["))
		self.assertEqual(history[0]["content"], f"[{left_out} earlier messages left out]")
		self.assertEqual(history[1], {"role": "assistant", "content": "Understood."})
		self.assertEqual(history[2]["role"], "user")
		self.assertTrue(history[2]["content"].startswith(f"ask {left_out // 2} "))
		self.assertLessEqual(sum(len(m["content"]) for m in history[2:]), self.BUDGET)
		self.assertTrue(history[-1]["content"].startswith("reply 9 "))

	def test_the_cut_moves_in_half_budget_jumps(self):
		starts = []
		for _ in range(16):
			self.exchange()
			starts.append(self.history()[0]["content"])

		changes = [i for i in range(1, len(starts)) if starts[i] != starts[i - 1]]
		self.assertGreater(len(changes), 1)
		# a half budget is three exchanges: the start holds for three turns, not one row a turn
		self.assertEqual({b - a for a, b in pairwise(changes)}, {3})

	def test_a_chat_of_approved_cards_is_still_cut_to_the_budget(self):
		# one prompt, then only server-started turns: no user row to cut at
		self.say("user", "build the site")
		for n in range(12):
			self.say("assistant", f"built page {n} " + "a" * 200)

		history = self.history()
		self.assertTrue(history[0]["content"].endswith("earlier messages left out]"))
		self.assertLessEqual(sum(len(m["content"]) for m in history[2:]), self.BUDGET)
		self.assertTrue(history[-1]["content"].startswith("built page 11 "))

	def test_the_cut_of_a_chat_of_approved_cards_holds_while_it_grows(self):
		rows = [{"role": "user"}] + [{"role": "assistant"}] * 24
		starts = [AISession.budget_start(rows[:n], [100] * n, 1000) for n in range(1, 26)]
		# cut every whole budget: the start holds for ten rows, then jumps ten
		self.assertEqual(starts, [0] * 10 + [10] * 10 + [20] * 5)
