import json

import frappe
from frappe.tests import IntegrationTestCase

from builder.lint import SiteLint, lint_component, lint_page, skill_module


def page_tree(*children: dict) -> list[dict]:
	root = {"blockId": "root", "element": "div", "originalElement": "body", "children": list(children)}
	return [root]


def styled(block_id: str, **styles: str) -> dict:
	return {"blockId": block_id, "element": "div", "baseStyles": styles, "children": []}


def messages(issues) -> list[str]:
	return [message for _, _, message in issues]


class TestPalette(IntegrationTestCase):
	def lint(self, roots: list[dict], tokens: dict[str, str] | None = None) -> list[str]:
		return messages(skill_module("lint").Linter(roots, tokens or {}, set()).run())

	def test_a_tree_of_hard_coded_colours_is_told_to_use_tokens(self):
		colours = ["#2b0a3d", "#ffb400", "#F2321F", "#1f3be0"]
		tree = page_tree(*(styled(f"b{i}", color=colour) for i, colour in enumerate(colours)))
		issues = self.lint(tree)
		self.assertEqual(sum("4 colours are hard-coded" in issue for issue in issues), 1)

	def test_a_few_colours_or_any_token_use_pass(self):
		few = page_tree(styled("a", color="#111"), styled("b", color="#222"), styled("c", color="#111111"))
		self.assertEqual(self.lint(few), [])
		themed = page_tree(
			*(styled(f"b{i}", color=c) for i, c in enumerate(["#111", "#222", "#333", "#444"])),
			styled("t", backgroundColor="var(--paper)"),
		)
		self.assertFalse(any("hard-coded" in issue for issue in self.lint(themed)))

	def test_a_colour_a_token_holds_is_named_once(self):
		tree = page_tree(
			styled("a", color="#121114"), styled("b", borderColor="#121114"), styled("c", color="#abcdef")
		)
		issues = [issue for issue in self.lint(tree, {"ink": "#121114", "font": "Inter"}) if "token" in issue]
		self.assertEqual(len(issues), 1)
		self.assertIn("var(--ink)", issues[0])
		self.assertIn("2 style(s)", issues[0])


class TestPageCode(IntegrationTestCase):
	def run_code(self, head_html="", body_html="", styles=None) -> list[str]:
		return messages(skill_module("page_code").PageCode(head_html, body_html, styles or {}).run())

	def test_uploaded_code_is_told_to_be_a_client_script(self):
		issues = self.run_code(
			head_html='<link rel="stylesheet" href="/files/site.css"><meta name="theme-color" content="#f00">',
			body_html='<script src="/files/engine.js"></script>'
			'<script src="https://cdn.example.com/gsap.js"></script>',
		)
		self.assertEqual(len(issues), 2)
		self.assertTrue(all("Builder Client Script" in issue for issue in issues))

	def test_important_is_flagged_outside_reduced_motion(self):
		css = (
			".hero { padding: 0 !important; }"
			"@media (prefers-reduced-motion: reduce) { * { animation: none !important; } .a { b: c !important } }"
			".card { color: red ! important; }"
		)
		issues = self.run_code(styles={"Motion": css})
		self.assertEqual(len(issues), 1)
		self.assertTrue(issues[0].startswith("2 !important"))
		self.assertEqual(
			self.run_code(styles={"Calm": "@media (prefers-reduced-motion) { * { x: y !important } }"}), []
		)


class TestSiteLint(IntegrationTestCase):
	def test_a_page_is_linted_from_its_draft_with_its_code(self):
		draft = page_tree({"blockId": "t", "element": "div", "innerHTML": "Invisible in the canvas"})
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"draft_blocks": json.dumps(draft),
				"blocks": json.dumps([{"blockId": "root", "element": "div"}]),
				"body_html": '<script src="/files/app.js"></script>',
			}
		)
		result = SiteLint().page(page)
		where = {issue["where"] for issue in result["issues"]}
		self.assertIn("body_html", where)
		self.assertTrue(any("non-text element" in issue["message"] for issue in result["issues"]))
		self.assertFalse(any("originalElement" in issue["message"] for issue in result["issues"]))
		self.assertEqual(result["errors"] + result["warnings"], len(result["issues"]))

	def test_a_site_component_lints_with_its_definitions(self):
		component = frappe.get_all("Builder Component", pluck="name", limit=1)
		if not component:
			self.skipTest("the site has no component")
		result = lint_component(component[0])
		self.assertEqual(result["errors"] + result["warnings"], len(result["issues"]))

	def test_a_guest_cannot_lint_a_page(self):
		page = frappe.get_all("Builder Page", pluck="name", limit=1)
		if not page:
			self.skipTest("the site has no page")
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				lint_page(page[0])
		finally:
			frappe.set_user("Administrator")
