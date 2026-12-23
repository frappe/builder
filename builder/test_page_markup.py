import json
import re

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import locks
from builder.builder.page_versions import save_page_version
from builder.page_markup import BUSY, KEEPS_DATA_SCRIPT, SETS_DATA_SCRIPT, edit_page, read_page, write_page

CARDS = """section {display:flex;gap:24px;padding:64px 32px} // Menu
  div {padding:24px;border-radius:12px;background:#fff8ee}
    h3 "Country loaf" {font-size:22px;color:#3b2a1a}
    p "Thursdays and Saturdays" {font-size:15px;color:#6b5440}
  div {padding:24px;border-radius:12px;background:#fff8ee}
    h3 "Seeded rye" {font-size:22px;color:#3b2a1a}
    p "Fridays" {font-size:15px;color:#6b5440}
  div {padding:24px;border-radius:12px;background:#fff8ee}
    h3 "Focaccia" {font-size:22px;color:#3b2a1a}
    p "Saturdays" {font-size:15px;color:#6b5440}
"""


INLINE_ITEMS = """section
  div repeat(breads=[{"name": "Focaccia"}, {"name": "Rye"}])
    p bind(text=name)
"""


class TestPageMarkup(IntegrationTestCase):
	def setUp(self):
		self.page = frappe.get_doc(
			{"doctype": "Builder Page", "page_title": "Markup Bakery", "route": "markup-bakery"}
		).insert()

	def draft(self) -> list:
		return json.loads(frappe.db.get_value("Builder Page", self.page.name, "draft_blocks") or "[]")

	def ref_of(self, text: str, marker: str) -> str:
		return re.search(rf"@([\w-]+) [^\n]*{re.escape(marker)}", text).group(1)

	def test_an_empty_page_points_to_write_page(self):
		frappe.db.set_value("Builder Page", self.page.name, {"draft_blocks": None, "blocks": None})

		self.assertIn("write_page builds it from markup", read_page(self.page.name))

	def test_write_page_builds_the_draft_and_answers_with_refs(self):
		reply = write_page(self.page.name, CARDS)

		self.assertIn("Wrote the draft", reply)
		self.assertIn('"Seeded rye"', reply)
		self.assertRegex(reply, r"@[\w-]+ h3")
		self.assertIn("Seeded rye", json.dumps(self.draft()))

	def test_read_page_shows_style_sets_and_refs(self):
		write_page(self.page.name, CARDS)

		text = read_page(self.page.name)

		self.assertIn("Markup Bakery", text)
		self.assertRegex(text, r"(?m)^\$s1 \{")
		self.assertRegex(text, r"@[\w-]+ h3 ")

	def test_read_page_reads_one_block_by_ref(self):
		write_page(self.page.name, CARDS)
		ref = self.ref_of(read_page(self.page.name), '"Focaccia"')

		text = read_page(self.page.name, ref=f"@{ref}")

		self.assertIn("Focaccia", text)
		self.assertNotIn("Seeded rye", text)
		with self.assertRaises(frappe.DoesNotExistError):
			read_page(self.page.name, ref="@zzzzzz")

	def test_edit_page_saves_what_applies_and_names_what_failed(self):
		write_page(self.page.name, CARDS)
		ref = self.ref_of(read_page(self.page.name), '"Focaccia"')

		reply = edit_page(self.page.name, f'@{ref} "Rosemary focaccia"\nremove @zzzzzz')

		self.assertIn("Applied 1 of 2", reply)
		self.assertIn("@zzzzzz not found", reply)
		self.assertIn("Rosemary focaccia", json.dumps(self.draft()))

	def test_edit_page_takes_the_style_sets_the_last_read_showed(self):
		write_page(self.page.name, CARDS)
		text = read_page(self.page.name)
		card_set = re.search(r"(?m)^\$(s\d+) \{[^\n]*background:#fff8ee", text).group(1)
		section = self.ref_of(text, "// Menu")

		edit_page(self.page.name, f"add @{section}\n  div ${card_set} // Sourdough card")

		card = next(block for block in walk(self.draft()[0]) if block.get("blockName") == "Sourdough card")
		self.assertEqual(card["baseStyles"].get("background"), "#fff8ee")

	def test_write_page_over_blocks_keeps_a_snapshot(self):
		write_page(self.page.name, CARDS)

		reply = write_page(self.page.name, 'section\n  h1 "Closed for Diwali"')

		snapshot = re.search(r"snapshot (\S+):", reply).group(1)
		self.assertTrue(frappe.db.exists("Builder Snapshot", snapshot))
		self.assertNotIn("Seeded rye", json.dumps(self.draft()))

	def test_markup_that_does_not_parse_leaves_the_draft_and_takes_no_snapshot(self):
		write_page(self.page.name, CARDS)
		before = self.snapshots()

		reply = write_page(self.page.name, "{{{")

		self.assertIn("FAILED", reply)
		self.assertIn("Seeded rye", json.dumps(self.draft()))
		self.assertEqual(self.snapshots(), before)

	def test_a_write_right_after_a_manual_snapshot_names_that_snapshot(self):
		write_page(self.page.name, CARDS)
		manual = save_page_version(self.page.name, "Manual", "Mine")

		reply = write_page(self.page.name, 'section\n  h1 "Closed for Diwali"')

		self.assertEqual(re.search(r"snapshot (\S+):", reply).group(1), manual)

	def test_inline_repeat_items_never_replace_a_data_script(self):
		frappe.db.set_value("Builder Page", self.page.name, "page_data_script", "data.breads = []")

		reply = write_page(self.page.name, INLINE_ITEMS)

		self.assertIn(KEEPS_DATA_SCRIPT, reply)
		self.assertEqual(
			frappe.db.get_value("Builder Page", self.page.name, "page_data_script"), "data.breads = []"
		)

	def test_inline_repeat_items_on_a_page_without_a_data_script_say_they_are_live(self):
		reply = write_page(self.page.name, INLINE_ITEMS)

		self.assertIn(SETS_DATA_SCRIPT, reply)
		self.assertIn("Focaccia", frappe.db.get_value("Builder Page", self.page.name, "page_data_script"))

	def snapshots(self) -> int:
		return frappe.db.count("Builder Snapshot", {"reference_name": self.page.name})

	def test_an_edit_waits_for_bobs_turn(self):
		write_page(self.page.name, CARDS)
		key = locks.page_key(self.page.name)
		token = locks.acquire(key, 30)
		try:
			with self.assertRaises(frappe.ValidationError) as raised:
				edit_page(self.page.name, "remove @zzzzzz")
			self.assertIn(BUSY, str(raised.exception))
		finally:
			locks.release(key, token)

	def test_a_guest_can_neither_read_nor_write(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				read_page(self.page.name)
			with self.assertRaises(frappe.PermissionError):
				write_page(self.page.name, CARDS)
		finally:
			frappe.set_user("Administrator")


def walk(block: dict):
	yield block
	for child in block.get("children") or []:
		yield from walk(child)
