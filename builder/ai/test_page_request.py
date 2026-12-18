"""The page writer gets the user's message this turn: told plainly what it picked when it answers a card,
with only the picked mockup, and the pages the turn read."""

import copy
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.page_request import SOURCE_CHARS, fresh_messages
from builder.ai.agent.tools.conversation import run_present_ui
from builder.ai.agent.tools.sketches import Sketch
from builder.ai.session import AISession, page_home
from builder.ai.test_page_changes import make_page

SHELF = "<div style=\"background:#1B1916;color:#d4a24c;font-family:'Fraunces', serif\">Spines</div>"
MAP = '<div style="background:#0f1a3a;color:#ffffff">Lines</div>'
DIRECTIONS = {
	"text": "Which direction?",
	"ui": [
		{
			"kind": "choices",
			"options": [
				{"label": "The Long Shelf", "description": "dark shelves", "sketch": SHELF},
				{"label": "The Line Map", "description": "a transit map", "sketch": MAP},
			],
		}
	],
}


def written(messages: list[dict]) -> str:
	"""Everything the writer reads, as one text."""
	parts = []
	for message in messages:
		content = message["content"]
		parts.extend([content] if isinstance(content, str) else [p.get("text", "") for p in content])
	return "\n".join(parts)


class TestWhatTheWriterIsGiven(IntegrationTestCase):
	def setUp(self):
		self.page = make_page("Home", f"pr-{frappe.generate_hash(length=6)}", [])
		self.session_id = AISession.create({"home": page_home(self.page)}).name
		self.say("Build a page for my bookshop")

	def say(self, text: str) -> None:
		AISession.try_append_message(self.session_id, "user", text, message_type="chat")

	def turn(self, prompt: str) -> AgentRunner:
		return AgentRunner(
			prompt, "m", "k", workspace=PageWorkspace(page_home(self.page)), session_id=self.session_id
		)

	def ask(self, card: dict) -> None:
		with (
			patch.object(Sketch, "screenshots", side_effect=lambda sketches: [None] * len(sketches)),
			patch("frappe.publish_realtime"),
		):
			# a copy: present_ui lifts each option's sketch off the card it is given
			run_present_ui(self.turn("Build a page for my bookshop").tool_context, copy.deepcopy(card))

	def writer_reads(self, prompt: str, brief="A bookshop page") -> str:
		self.say(prompt)
		return written(fresh_messages(self.turn(prompt).tool_context, brief))

	def test_it_reads_the_users_message_this_turn(self):
		text = self.writer_reads("Make it feel like a reading room")

		self.assertIn("THE USER'S MESSAGE THIS TURN:\nMake it feel like a reading room", text)
		self.assertNotIn("answers your card", text)

	def test_a_picked_direction_is_named_and_only_its_mockup_comes_along(self):
		self.ask(DIRECTIONS)

		text = self.writer_reads("The Long Shelf: dark shelves")

		self.assertIn('answers your card "Which direction?": they picked "The Long Shelf"', text)
		self.assertIn("the card's other options are not the plan", text)
		self.assertEqual(text.count(SHELF), 1)
		self.assertNotIn(MAP, text)

	def test_an_answer_in_their_own_words_brings_no_mockup(self):
		self.ask(DIRECTIONS)

		text = self.writer_reads("Something warmer, like a cafe")

		self.assertIn("in their own words, naming none of its options", text)
		self.assertNotIn(SHELF, text)
		self.assertNotIn(MAP, text)

	def test_an_earlier_card_keeps_its_mockups_when_a_follow_up_card_is_answered(self):
		# the earlier pick is in the history after its card, and the follow-up brings no mockup of it
		self.ask(DIRECTIONS)
		self.say("The Long Shelf: dark shelves")
		self.ask({"text": "Which?", "ui": [{"kind": "choices", "options": [{"label": "Events"}]}]})

		text = self.writer_reads("Events")

		self.assertIn('they picked "Events"', text)
		self.assertIn(SHELF, text)

	def test_of_two_labels_one_holds_the_longer_is_picked(self):
		self.ask(
			{
				"text": "Which?",
				"ui": [{"kind": "choices", "options": [{"label": "Shelf"}, {"label": "Long Shelf"}]}],
			}
		)

		self.assertIn('they picked "Long Shelf".', self.writer_reads("Long Shelf"))

	def test_the_pages_read_this_turn_come_along_shortened(self):
		self.say("Use my old site, oldshop.example")
		runner = self.turn("Use my old site, oldshop.example")
		runner.tool_context.web_reads.extend(
			["https://oldshop.example/ — 'Old Shop'\nOpen daily. " + "x" * 9000]
		)

		text = written(fresh_messages(runner.tool_context, "A bookshop page"))

		self.assertIn("PAGES READ THIS TURN", text)
		self.assertIn("https://oldshop.example/ — 'Old Shop'\nOpen daily.", text)
		self.assertIn("x" * (SOURCE_CHARS // 2), text)
		self.assertNotIn("x" * SOURCE_CHARS, text)
