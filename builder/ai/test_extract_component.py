from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.tools.components import run_extract_component


class TestExtractComponent(IntegrationTestCase):
	def test_the_component_is_committed_before_the_editor_hears_of_it(self):
		events = []
		header = {
			"blockId": "header",
			"element": "header",
			"children": [{"blockId": "logo", "element": "p", "innerHTML": "Acme"}],
		}
		ctx = SimpleNamespace(
			workspace=SimpleNamespace(
				root={"blockId": "root", "element": "div", "children": [header]},
				replace_blocks=lambda turn, blocks: events.append("set_page_blocks"),
			),
		)

		with patch.object(frappe.db, "commit", side_effect=lambda: events.append("commit")):
			result = run_extract_component(ctx, {"block_id": "header", "component_name": "Acme Header"})

		self.assertIn("Extracted 'Acme Header'", result)
		self.assertEqual(events, ["commit", "set_page_blocks"])
