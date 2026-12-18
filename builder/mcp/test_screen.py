"""The screen a Builder tab shares (builder.ai.screen), as an outside agent reads it (builder.mcp.tools.screen)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import markup
from builder.ai.agent.context import ContextProvider
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.page_writer import load_page_root
from builder.ai.screen import SCREEN_KEY, share_screen
from builder.ai.session import page_home
from builder.ai.test_page_changes import heading, make_page
from builder.mcp import tools
from builder.mcp.tools import screen


class SectionScreen(ContextProvider):
	def __init__(self, section: str):
		self.section = section

	def text(self, turn) -> str:
		return f"The user has the shop's {self.section} open."


class ShopWorkspace(PageWorkspace):
	screen_keys = ("section",)

	@property
	def context_providers(self) -> tuple:
		return (SectionScreen(self.screen_context["section"]), *super().context_providers)


def share_shop_screen():
	with patch("builder.ai.screen.get_workspace_class", return_value=ShopWorkspace):
		share_screen("acme/shop", {"section": "orders"})


class TestScreen(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.cache.delete_value(SCREEN_KEY.format(user=frappe.session.user))

	def read(self) -> str:
		outcome = tools.run("read_screen", {})
		self.assertNotIn("error", outcome)
		return outcome["text"]

	def test_the_editor_tells_its_page_and_the_selected_blocks_by_ref(self):
		route = f"screen-{frappe.generate_hash(length=6)}"
		page_id = make_page("Morning", route, [heading("screenhd01", "Hello")])
		selected = [
			{"id": "screenhd01", "label": "Heading 'Hello'"},
			{"id": "notsaved01", "label": "New block"},
		]
		share_screen(page_home(page_id), {"selected_blocks": selected})
		text = self.read()
		self.assertIn(f"on the page 'Morning' (route: {route}, id: {page_id})", text)
		ref = markup.short_refs(load_page_root(page_id))["screenhd01"]
		self.assertIn(f"Selected on the canvas: @{ref} (Heading 'Hello').", text)
		self.assertNotIn("New block", text)

	def test_a_page_deleted_since_it_was_shared(self):
		page_id = make_page("Gone", f"screen-{frappe.generate_hash(length=6)}", [heading("screenhd02", "Hi")])
		share_screen(page_home(page_id), {"selected_blocks": [{"id": "screenhd02", "label": "Heading"}]})
		frappe.db.delete("Builder Page", page_id)
		self.assertTrue(self.read().endswith("the editor, on a page that was deleted since."))

	def test_a_view_tells_what_its_workspace_tells_bob(self):
		share_shop_screen()
		with patch("builder.mcp.tools.screen.get_workspace_class", return_value=ShopWorkspace):
			text = self.read()
		self.assertIn("the plugin view acme/shop.", text)
		self.assertIn("The user has the shop's orders open.", text)

	def test_a_view_of_a_plugin_that_is_gone_tells_only_its_name(self):
		share_shop_screen()
		self.assertTrue(self.read().endswith("the plugin view acme/shop."))

	def test_no_screen_and_a_screen_too_large_to_keep(self):
		self.assertEqual(self.read(), screen.NO_SCREEN)
		with self.assertRaises(frappe.ValidationError):
			share_screen("dashboard", {"canvas_theme": "x" * 5000})
		self.assertEqual(self.read(), screen.NO_SCREEN)
