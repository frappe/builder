import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.edits import EditScript
from builder.ai.agent.tree import WorkingTree
from builder.builder.component_versions import ensure_component_version


def nav_component():
	link = {
		"blockId": "link",
		"element": "a",
		"innerHTML": "Terms",
		"attributes": {"href": "/terms"},
		"customAttributes": {"target": "_blank"},
		"baseStyles": {"color": "red"},
	}
	block = {"blockId": "nav", "element": "nav", "children": [link]}
	return frappe.get_doc(
		{
			"doctype": "Builder Component",
			"component_name": f"Render Check Nav {frappe.generate_hash(length=6)}",
			"block": frappe.as_json(block),
		}
	).insert()


def page(component) -> dict:
	price = {
		"blockId": "price123",
		"element": "span",
		"innerHTML": "$9",
		"dynamicValues": [
			{"property": "innerHTML", "type": "key", "key": "price", "comesFrom": "dataScript"}
		],
	}
	title = {"blockId": "title123", "element": "h1", "innerHTML": "Hi", "baseStyles": {"fontSize": "48px"}}
	header = {
		"blockId": "header12",
		"element": "div",
		"extendedFromComponent": component.name,
		"componentVersion": ensure_component_version(component.name),
		"children": [
			{"blockId": "hlink123", "isChildOfComponent": component.name, "referenceBlockId": "link"}
		],
	}
	hero = {
		"blockId": "hero1234",
		"element": "section",
		"baseStyles": {"padding": "96px"},
		"children": [title, price],
	}
	return {"blockId": "root", "element": "div", "children": [header, hero]}


class TestRenderCheck(IntegrationTestCase):
	"""An edit the tree took but the page doesn't show comes back as a failure, saying what the page shows."""

	def setUp(self):
		super().setUp()
		self.tree = WorkingTree(page(nav_component()))

	def run_script(self, text: str) -> str:
		return EditScript(self.tree).run(text)[0]

	def test_a_patch_the_page_shows_reports_plainly(self):
		report = self.run_script(
			'@title123 h2.lead "Hello" [data-x=1] {font-size:56px;color:$ink} m{font-size:32px} :hover{opacity:.8}\n'
			"@hero1234 {padding:}"
		)

		self.assertEqual(report, "Applied 2 op(s).")

	def test_removing_what_a_component_sets_fails_with_what_still_renders(self):
		report = self.run_script("@hlink123 [-target] {color:}")

		self.assertIn("FAILED line 1: @hlin", report)
		self.assertIn('still renders target="_blank"', report)
		self.assertIn("still renders color: red", report)
		self.assertIn("edit_component", report)
		self.assertTrue(report.startswith("Applied 1 op(s)."))

	def test_an_instance_override_shows(self):
		report = self.run_script('@hlink123 [target=_self] {color:blue} "Privacy"')

		self.assertNotIn("FAILED", report)

	def test_a_text_patch_on_bound_text_says_the_data_shows(self):
		report = self.run_script('@price123 "$12"')

		self.assertIn("FAILED line 1", report)
		self.assertIn("shows its bound data", report)
		self.assertIn("bind(text=)", report)

	def test_text_bound_in_the_same_patch_is_its_fallback_on_purpose(self):
		report = self.run_script(
			'@title123 "Our plans" bind(text=title)\n@hero1234 [title=Hero] bind(title=name)'
		)

		self.assertEqual(report, "Applied 2 op(s).")

	def test_an_element_the_tree_kept_names_what_renders(self):
		report = self.run_script("@title123 script")

		self.assertIn("renders as <h1>", report)

	def test_a_block_removed_later_in_the_script_is_not_checked(self):
		report = self.run_script('@price123 "$12"\nremove @price123')

		self.assertNotIn("FAILED", report)
