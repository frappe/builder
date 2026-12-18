import json
from types import SimpleNamespace

from frappe.tests import UnitTestCase

from builder.ai.eval import ScenarioRun
from builder.ai.eval.measures import (
	PageMeasure,
	card_measures,
	is_reflex,
	motion_measures,
	question_count,
	reply_measures,
	run_measures,
)
from builder.ai.eval.scenarios import Scenario

LABEL = {
	"element": "p",
	"innerHTML": "STUDIO HOURS",
	"baseStyles": {"textTransform": "uppercase", "fontSize": "11px"},
}


def section(*children, **styles) -> dict:
	return {"element": "section", "baseStyles": styles, "children": list(children)}


def page(*sections) -> dict:
	return {"element": "div", "baseStyles": {"backgroundColor": "#F4F0E8"}, "children": list(sections)}


class TestPageMeasures(UnitTestCase):
	def test_counts_a_band_with_only_labels_or_nothing_as_empty(self):
		root = page(
			section(LABEL, backgroundColor="#23201C"),
			section(padding="64px 24px"),
			section(),
			section({"element": "p", "innerHTML": "Wheel throwing, four Saturdays"}),
			section({"element": "img", "attributes": {"src": "/files/kiln.jpg"}}),
			section({"element": "div", "isRepeaterBlock": True}),
		)

		self.assertEqual(PageMeasure(root).measures()["empty_sections"], 2)

	def test_a_panel_a_link_opens_is_not_content_waiting_on_a_script(self):
		panel = {"element": "div", "baseStyles": {"visibility": "hidden", "target:visibility": "visible"}}
		sheet = {"element": "div", "baseStyles": {"display": "none", "target:display": "flex"}}
		hamburger = {"element": "a", "baseStyles": {"display": "none"}, "mobileStyles": {"display": "flex"}}
		caption = {"element": "p", "baseStyles": {"opacity": "0", "hover:opacity": "1"}}
		reveal = {"element": "p", "baseStyles": {"opacity": "0", "transition": "opacity .6s ease"}}
		unopened = {"element": "div", "baseStyles": {"display": "none", "position": "fixed"}}

		root = page(section(panel, sheet, hamburger, caption, reveal, unopened))

		self.assertEqual(PageMeasure(root).measures()["hidden_start"], 3)

	def test_region_links_placed_in_percent_need_no_phone_fallback(self):
		placed = {"position": "absolute", "left": "31%", "top": "42%", "width": "6%", "height": "9%"}
		region = {"element": "a", "baseStyles": placed}
		card = {"element": "div", "baseStyles": {**placed, "width": "40%", "height": "40%"}}
		sticker = {"element": "p", "baseStyles": {"position": "absolute", "left": "55%", "top": "10%"}}

		root = page(section(region, card, sticker, position="relative"))

		self.assertEqual(PageMeasure(root).measures()["no_mobile_fallback"], 2)

	def test_a_reflex_face_counts_in_any_of_its_cuts(self):
		self.assertTrue(is_reflex("Cormorant Garamond"))
		self.assertTrue(is_reflex("IBM Plex Sans"))
		self.assertFalse(is_reflex("Bodoni Moda"))

	def test_tells_motion_that_hides_content_from_motion_that_adds_to_it(self):
		css = (
			"@media (prefers-reduced-motion: no-preference) { .x-track { animation: x 40s linear infinite } }"
			"@keyframes x { to { transform: translateX(-50%) } }"
			".x-reveal { opacity: 0 } .x-dim { opacity: 0.4 }"
		)

		self.assertEqual(
			motion_measures(css),
			{"keyframes": 1, "scroll_linked": 0, "reduced_motion_guard": 1, "hidden_start": 1},
		)

	def test_reads_the_failed_tool_calls_off_the_turns_context(self):
		runner = SimpleNamespace(
			usage={"calls": 2, "per_call": [{"completion": 40}, {"completion": 900}]},
			trace=[{}, {}],
			stop_reason="end_turn",
			tool_context=SimpleNamespace(tool_failures=["edit_page: no such block"]),
		)

		measures = run_measures(runner, 12.4)

		self.assertEqual((measures["tool_failures"], measures["longest_output"]), (1, 900))

	def test_counts_replies_that_narrate_the_turn(self):
		reply = "I tightened the layout; the latest preview couldn't be refreshed after a rejected edit."

		self.assertEqual(reply_measures(reply)["process_talk"], 2)


class TestCardMeasures(UnitTestCase):
	def test_counts_colour_questions_and_tiles_on_the_stock_cream(self):
		ui = [
			{"kind": "color_input", "colors": [{"label": "Background", "value": "#F5F1E8"}]},
			{
				"kind": "choices",
				"options": [
					{"label": "The Practice Journal", "colors": ["#F4F0E7", "#233A32", "#C97855"]},
					{"label": "The Signal Board", "colors": ["#171916", "#C5E94C"]},
				],
			},
		]

		card = card_measures({"metadata_json": json.dumps({"ui": ui})})

		self.assertEqual((card["colour_steps"], card["stock_tiles"]), (1, 1))


class TestScenarioGates(UnitTestCase):
	def broke(self, result: dict, **scenario) -> list[str]:
		run = ScenarioRun(Scenario("s", "p", **scenario), "m", None, "/tmp")
		return run.broke(result)

	def test_the_stock_look_fails_only_where_the_look_was_left_to_bob(self):
		result = {"page": {"cream_ground": 1, "reflex_faces": 0}}

		self.assertEqual(self.broke(result, fresh_look=True), ["stock_look"])
		self.assertEqual(self.broke(result), [])

	def test_a_colour_question_fails_any_scenario(self):
		result = {"card": None, "first_card": {"colour_steps": 1}}

		self.assertEqual(self.broke(result), ["colour_step"])

	def test_a_card_longer_than_the_scenario_allows_fails_it(self):
		result = {"card": {"colour_steps": 0, "asks": 9}, "first_card": None}

		self.assertEqual(self.broke(result, max_asks=3), ["long_card"])
		self.assertEqual(self.broke(result), [])
		self.assertEqual(self.broke({"card": {"colour_steps": 0, "asks": 3}}, max_asks=3), [])

	def test_an_own_answer_box_after_a_question_is_part_of_it(self):
		guesses = {"kind": "choices", "options": [{"label": "Every Sunday"}, {"label": "When it rains"}]}
		own = {"kind": "input"}
		named = {"kind": "input", "label": "Where do you keep them?"}

		self.assertEqual(question_count([guesses, own, named, {"kind": "actions", "buttons": []}]), 2)
		self.assertEqual(question_count([own]), 1)
		self.assertEqual(question_count([guesses, {"kind": "text", "text": "And the notebooks?"}, own]), 2)
