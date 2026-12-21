import json

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.tools.data import CODE_FIELD_CAP, FIELD_CAP, get_document, query_records


def read(request: dict):
	return json.loads(get_document(None, request))


class TestGetDocument(IntegrationTestCase):
	def test_returns_code_fields_nearly_whole(self):
		style = "\n".join(f".rule-{i} {{ color: red; }}" for i in range(200))
		frappe.db.set_single_value("Builder Settings", "style", style)

		out = read({"doctype": "Builder Settings", "fields": ["style"]})

		self.assertGreater(len(out["style"]), 1001)  # the old generic cap shredded these
		self.assertLessEqual(len(out["style"]), CODE_FIELD_CAP + 1)

	def test_flags_a_field_that_does_not_exist(self):
		out = read({"doctype": "Builder Settings", "fields": ["no_such_field"]})

		self.assertIn("no field 'no_such_field'", out["no_such_field"])


class TestGetDocumentRecordPermission(IntegrationTestCase):
	"""ToDo is readable by its owner or assignee only: the record decides, not the DocType"""

	def setUp(self):
		email = "bob-reader@example.com"
		self.reader = (
			frappe.db.get_value("User", {"email": email})
			or frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "Reader", "send_welcome_email": 0}
			)
			.insert(ignore_permissions=True)
			.name
		)
		frappe.get_doc("User", self.reader).add_roles("Desk User")
		self.theirs = frappe.get_doc({"doctype": "ToDo", "description": "not yours"}).insert().name
		frappe.set_user(self.reader)
		self.mine = frappe.get_doc({"doctype": "ToDo", "description": "yours"}).insert().name

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_refuses_a_record_the_user_cannot_read(self):
		self.assertIn("permission", read({"doctype": "ToDo", "name": self.theirs})["error"])

	def test_reads_a_record_the_user_can_read(self):
		self.assertEqual(read({"doctype": "ToDo", "name": self.mine})["description"], "yours")


class TestQueryRecords(IntegrationTestCase):
	def test_bounds_page_block_trees_and_long_values(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Big Page",
				"meta_description": "x" * 5000,
				"draft_blocks": json.dumps([{"element": "div", "innerHTML": "y" * 50000}]),
			}
		).insert()

		rows = json.loads(
			query_records(
				None,
				{
					"doctype": "Builder Page",
					"fields": ["name", "draft_blocks", "meta_description"],
					"filters": {"name": page.name},
				},
			)
		)

		self.assertIn(f"read_page('{page.name}')", rows[0]["draft_blocks"])
		self.assertLessEqual(len(rows[0]["meta_description"]), FIELD_CAP + 1)

	def test_names_an_unknown_field_and_the_fields_to_use_instead(self):
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Field Probe"}).insert()
		request = {"doctype": "Builder Page", "filters": {"name": page.name}}

		refused = json.loads(query_records(None, {**request, "fields": ["name", "title"]}))
		rows = json.loads(query_records(None, {**request, "fields": ["name", "page_title"]}))

		self.assertIn("no field 'title' on Builder Page", refused["error"])
		self.assertIn("page_title", refused["error"])
		self.assertEqual(rows, [{"name": page.name, "page_title": "Field Probe"}])


class TestQueryRecordsPaging(IntegrationTestCase):
	def query(self, **args):
		filters = {"page_title": ["like", "Paging Probe %"]}
		return json.loads(query_records(None, {"doctype": "Builder Page", "filters": filters, **args}))

	def test_says_when_more_records_match(self):
		for n in range(3):
			frappe.get_doc({"doctype": "Builder Page", "page_title": f"Paging Probe {n}"}).insert()

		first = self.query(limit=2)
		rest = self.query(limit=2, start=first["next_start"])

		self.assertEqual(len(first["records"]), 2)
		self.assertEqual(first["next_start"], 2)
		self.assertIn("More records match", first["more"])
		self.assertEqual(len(rest), 1)
