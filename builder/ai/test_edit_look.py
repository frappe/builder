from io import BytesIO
from unittest.mock import patch

import frappe
from bs4 import BeautifulSoup
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai import llm
from builder.ai.agent.edits import EditScript
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.look import Locator
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.tools.capture import SPAN_CHECK
from builder.ai.agent.tree import WorkingTree
from builder.ai.session import AISession, page_home
from builder.ai.test_edits import page
from builder.ai.test_page_changes import ScriptedModel, make_page


class TestWhatChangesTheLook(UnitTestCase):
	def visual(self, script: str) -> list[str]:
		edit = EditScript(WorkingTree(page()))
		edit.run(script)
		return edit.visual

	def test_words_and_links_leave_the_look_alone(self):
		self.assertEqual(self.visual('@hero "New" [href=/y] // Hero'), [])

	def test_styles_classes_and_pictures_change_it(self):
		self.assertEqual(self.visual("@hero {padding:40px}"), ["hero12345"])
		self.assertEqual(self.visual("@title [src=/files/a.png]"), ["title1234"])
		self.assertEqual(self.visual("@title .wide"), ["title1234"])

	def test_a_block_added_or_moved_changes_it_and_one_removed_changes_its_parent(self):
		self.assertEqual(self.visual("remove @title"), ["hero12345"])
		self.assertEqual(self.visual("move @footer before @hero"), ["footer123"])
		[added] = self.visual('add @hero\nh2 "More"')
		self.assertNotIn(added, ("hero12345", "title1234"))


def section(block_id: str, padding: str, title: str) -> dict:
	"""A section whose heading is styled like every other section's."""
	return {
		"blockId": block_id,
		"element": "section",
		"baseStyles": {"padding": padding},
		"children": [
			{
				"blockId": f"{block_id}h",
				"element": "h2",
				"innerHTML": title,
				"baseStyles": {"fontSize": "40px", "color": "#111111"},
			}
		],
	}


def screenshot(width: int) -> bytes:
	from PIL import Image

	buffer = BytesIO()
	Image.new("RGB", (width, 3000), "white").save(buffer, "WEBP")
	return buffer.getvalue()


class Chromium:
	"""The capture without a browser: the scope it was asked about, and a page-sized picture."""

	def __init__(self):
		self.scopes = []
		self.renders = 0

	def render(self, markup, **kwargs):
		self.renders += 1
		kwargs["inspect"](self)
		return screenshot(kwargs["width"])

	def evaluate(self, page, function, scope=None):
		self.scopes.append(scope)
		return [1200, 1400] if function == SPAN_CHECK else []

	def __enter__(self):
		self.patches = [
			patch("builder.html_preview_image.render_full_page", side_effect=self.render),
			patch("builder.html_preview_image.capture_document", return_value=screenshot(390)),
			patch("builder.html_preview_image.evaluate", side_effect=self.evaluate),
			patch("builder.ai.models.ModelRegistry.supports_vision", return_value=True),
			patch("builder.ai.agent.tools.preview.refresh_page_thumbnail"),
		]
		for p in self.patches:
			p.start()
		return self

	def __exit__(self, *exc):
		for p in self.patches:
			p.stop()

	def set_device_metrics(self, width, height):
		pass


class TestLookAfterAnEdit(IntegrationTestCase):
	"""A turn commits every round (AgentRunner.checkpoint): the commit is patched out so the class
	rollback removes what the turns write."""

	def setUp(self):
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)
		tag = frappe.generate_hash(length=6)
		sections = [section("intro1234", "40px", "Intro"), section("plans1234", "64px", "Plans")]
		self.page_id = make_page("Look", f"look-{tag}", sections)
		self.session_id = AISession.create({"home": page_home(self.page_id)}).name

	def run_turn(self, *rounds) -> AgentRunner:
		self.runner = AgentRunner(
			"change it",
			"m",
			"k",
			workspace=PageWorkspace(page_home(self.page_id)),
			session_id=self.session_id,
		)
		self.model = ScriptedModel(*rounds)
		with (
			patch.object(llm, "complete_with_tools", self.model),
			patch("frappe.publish_realtime"),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			self.runner.run()
		return self.runner

	def reply(self) -> str:
		return AISession.get(self.session_id).get_messages()[-1]["content"]

	def results(self) -> list[str]:
		return [m["content"] for m in self.model.messages if m["role"] == "tool"]

	def test_a_shared_style_is_found_inside_the_section_that_holds_it(self):
		workspace = PageWorkspace(page_home(self.page_id))
		workspace.open(AgentRunner("hi", "m", "k", workspace=workspace))
		markup = frappe.get_doc("Builder Page", self.page_id).get_preview_html()

		scope = Locator(workspace.tree, markup).selector(["plans1234h", "intro1234"])

		found = BeautifulSoup(markup, "html.parser").select(scope)
		self.assertEqual([tag.get_text(strip=True) for tag in found], ["Intro", "Plans"])
		self.assertEqual([tag.name for tag in found], ["section", "h2"])

	def test_a_reply_on_a_restyle_waits_for_one_look_then_goes_out(self):
		with Chromium() as chromium:
			self.run_turn(
				[
					(
						"edit_page",
						{"ops": "@plans1234h {color:#b42318}", "reply": "The Plans heading is red now."},
					)
				],
				"",
			)

		self.assertIn("LOOK before your reply goes out", self.results()[0])
		captions = [
			m["content"][0]["text"]
			for m in self.model.messages
			if m["role"] == "user" and isinstance(m["content"], list)
		]
		self.assertEqual(
			[caption.rsplit(" (", 1)[1] for caption in captions],
			["desktop, light mode):", "mobile, light mode):"],
		)
		self.assertTrue(chromium.scopes[0].startswith(".fb-"), chromium.scopes[0])
		self.assertEqual(self.reply(), "The Plans heading is red now.")
		self.assertEqual(self.runner.workspace.preview_count, 1)

	def test_words_written_after_the_look_replace_the_held_reply(self):
		with Chromium():
			self.run_turn(
				[("edit_page", {"ops": "@plans1234h {color:#b42318}", "reply": "Red."})],
				"Red, though it now sits close to the price.",
			)

		self.assertEqual(self.reply(), "Red, though it now sits close to the price.")

	def test_a_held_reply_is_dropped_when_the_page_changes_after_the_look(self):
		with Chromium():
			self.run_turn(
				[("edit_page", {"ops": "@plans1234h {color:#b42318}", "reply": "The heading is red now."})],
				[("edit_page", {"ops": "@plans1234h {color:#1d4ed8}"})],
				"",
			)

		self.assertNotIn("red", self.reply())

	def test_new_words_go_out_with_no_look(self):
		with Chromium() as chromium:
			self.run_turn([("edit_page", {"ops": '@plans1234h "Pricing"', "reply": "Renamed it Pricing."})])

		self.assertEqual(chromium.renders, 0)
		self.assertEqual(self.reply(), "Renamed it Pricing.")

	def test_the_turn_looks_once(self):
		with Chromium() as chromium:
			self.run_turn(
				[("edit_page", {"ops": "@plans1234h {color:#b42318}", "reply": "Red."})],
				[("edit_page", {"ops": "@plans1234h {color:#7a271a}", "reply": "A deeper red."})],
			)

		self.assertEqual(chromium.renders, 1)
		self.assertEqual(["LOOK" in result for result in self.results()], [True, False])
		self.assertEqual(self.reply(), "A deeper red.")

	def test_a_preview_after_the_restyle_is_the_look(self):
		with (
			Chromium() as chromium,
			patch("builder.ai.agent.tools.preview.attach_to_model", return_value=(1, True)),
		):
			self.run_turn(
				[("edit_page", {"ops": "@plans1234h {color:#b42318}"})],
				[("preview_page", {})],
				[("edit_page", {"ops": '@plans1234h "Pricing"', "reply": "Red, and renamed."})],
			)

		self.assertNotIn("LOOK", "".join(self.results()))
		self.assertEqual(chromium.renders, 1)  # the preview's
		self.assertEqual(self.reply(), "Red, and renamed.")

	def test_a_model_without_eyes_replies_at_once(self):
		with Chromium(), patch("builder.ai.models.ModelRegistry.supports_vision", return_value=False):
			self.run_turn([("edit_page", {"ops": "@plans1234h {color:#b42318}", "reply": "Red."})])

		self.assertEqual(self.reply(), "Red.")
