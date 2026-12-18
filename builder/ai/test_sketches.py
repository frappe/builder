from unittest.mock import patch

from frappe.tests import IntegrationTestCase

from builder.ai.agent.tools.sketches import Sketch


def card(*options) -> list[dict]:
	return [{"kind": "choices", "options": list(options)}]


SHELF = "<div style=\"background:#1B1916;color:#d4a24c;font-family:'Fraunces', serif\">Spines</div>"


class TestSketches(IntegrationTestCase):
	@patch(
		"builder.ai.agent.tools.sketches.save_image",
		side_effect=lambda image: f"/private/files/{image.decode()}.webp",
	)
	@patch("builder.html_preview_image.render_screens", side_effect=lambda docs, width, height: [b"a", b"b"])
	def test_each_sketch_becomes_its_tiles_screenshot_in_one_render(self, render, _save):
		ui = card(
			{"label": "The Long Shelf", "sketch": SHELF}, {"label": "The Line Map", "sketch": "<p>Lines</p>"}
		)

		Sketch.render_into(ui, Sketch.take(ui))

		self.assertEqual(render.call_count, 1)
		self.assertEqual(len(render.call_args.args[0]), 2)
		self.assertEqual(render.call_args.kwargs, {"width": 1280, "height": 800})
		self.assertEqual(
			[o["screenshot"] for o in ui[0]["options"]], ["/private/files/a.webp", "/private/files/b.webp"]
		)
		self.assertTrue(all("sketch" not in o for o in ui[0]["options"]))

	def test_the_look_stays_on_the_option_for_replay_and_the_cream_check(self):
		ui = card({"label": "The Long Shelf", "sketch": SHELF})

		Sketch.take(ui)

		self.assertEqual(
			ui[0]["options"][0]["look"], {"fonts": ["Fraunces"], "colors": ["#1b1916", "#d4a24c"]}
		)

	def test_a_sketch_loads_only_what_the_policy_allows_and_its_fonts(self):
		document = Sketch(SHELF).document()

		self.assertIn("Content-Security-Policy", document)
		self.assertIn("default-src 'none'", document)
		self.assertIn("fonts.googleapis.com/css2?family=Fraunces", document)
		self.assertLess(document.index("Content-Security-Policy"), document.index("Spines"))

	def test_a_sketch_renders_as_a_still_picture(self):
		markup = (
			"<script>fetch('/x')</script><div onclick=\"go()\" style='color:red'>Hi</div>"
			"<ifr<script></script>ame src='/app'></iframe><meta http-equiv='refresh' content='0;url=/'>"
			"<a href='javascript:go()'>x</a>"
		)

		still = Sketch(markup).still()

		for active in ("<script", "onclick", "<iframe", "http-equiv", "javascript:"):
			self.assertNotIn(active, still)
		self.assertIn("<div style='color:red'>Hi</div>", still)

	def test_only_a_render_makes_a_screenshot(self):
		ui = card({"label": "A", "screenshot": "/private/files/someone-elses.webp", "look": {"fonts": ["X"]}})

		Sketch.take(ui)

		self.assertEqual(ui[0]["options"][0], {"label": "A"})

	@patch("builder.html_preview_image.render_screens", side_effect=ImportError("no in-process chromium"))
	def test_without_a_renderer_the_tile_keeps_its_words(self, _render):
		ui = card({"label": "The Long Shelf", "sketch": SHELF, "colors": ["#0f1a3a"]})

		Sketch.render_into(ui, Sketch.take(ui))

		self.assertNotIn("screenshot", ui[0]["options"][0])
		self.assertEqual(ui[0]["options"][0]["colors"], ["#0f1a3a"])

	def test_the_cards_history_keeps_each_sketch_to_vary_later(self):
		ui = card(
			{"label": "The Long Shelf", "sketch": SHELF},
			{"label": "Huge", "sketch": "<p>" + "x" * 7000 + "</p>"},
		)

		replay = Sketch.replay(ui, Sketch.take(ui))

		self.assertIn("The Long Shelf:\n" + SHELF, replay)
		self.assertNotIn("Huge:", replay)

	def test_a_picked_mockup_reaches_the_build_by_its_screenshot(self):
		from builder.ai.agent.tools.conversation import option_text

		line = option_text(
			{
				"label": "The Long Shelf",
				"screenshot": "/private/files/a.webp",
				"look": {"fonts": ["Fraunces"]},
			}
		)

		self.assertIn("[mockup screenshot: /private/files/a.webp]", line)
		self.assertIn("fonts Fraunces", line)

	def test_one_mockup_reads_back_out_of_the_cards_history(self):
		ui = card(
			{"label": "The Long Shelf", "sketch": SHELF},
			{"label": "The Line Map", "sketch": "<p>Lines</p>\n\n<p>Stops</p>"},
			{"label": "Something else"},
		)
		history = "Which look?\n* The Long Shelf\n* The Line Map" + Sketch.replay(ui, Sketch.take(ui))
		labels = ["The Long Shelf", "The Line Map", "Something else"]

		self.assertEqual(Sketch.replayed(history, "The Long Shelf", labels), SHELF)
		self.assertEqual(Sketch.replayed(history, "The Line Map", labels), "<p>Lines</p>\n\n<p>Stops</p>")
		self.assertIsNone(Sketch.replayed(history, "Something else", labels))
		self.assertEqual(Sketch.without_replay(history), "Which look?\n* The Long Shelf\n* The Line Map")
