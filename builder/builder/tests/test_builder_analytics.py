from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.builder_analytics import (
	CLICK_FIELDS,
	VIEW_FIELDS,
	DuckDBConnection,
	get_overall_analytics,
	get_page_ctr,
	setup_table,
)

TEST_TABLE = "test_snapshot"
TEST_CLICKS_TABLE = "test_snapshot_clicks"
DATE_RANGE = {"from_date": "2026-01-01", "to_date": "2026-01-31"}


class TestBuilderAnalytics(IntegrationTestCase):
	def tearDown(self):
		with DuckDBConnection() as db:
			db.execute(f"DROP TABLE IF EXISTS {TEST_TABLE}")

	def test_setup_table_snapshots_the_doctype(self):
		frappe.get_doc(
			{"doctype": "Builder Page Click", "path": "snapshot-test", "element": "button", "is_unique": 1}
		).insert(ignore_permissions=True)

		setup_table(TEST_TABLE, "Builder Page Click", CLICK_FIELDS)

		with DuckDBConnection(read_only=True) as db:
			rows = db.execute(
				f"SELECT element, is_unique FROM {TEST_TABLE} WHERE path = 'snapshot-test'"
			).fetchall()
		self.assertEqual(rows, [("button", 1)])

	def test_setup_table_snapshots_every_web_page_view(self):
		# more than get_all's default page of 20
		for _ in range(25):
			view = frappe.get_doc({"doctype": "Web Page View", "path": "snapshot-test"}).insert(
				ignore_permissions=True
			)
			self.addCleanup(view.delete, ignore_permissions=True)

		setup_table(TEST_TABLE, "Web Page View", VIEW_FIELDS)

		with DuckDBConnection(read_only=True) as db:
			rows = db.execute(f"SELECT COUNT(*) FROM {TEST_TABLE} WHERE path = 'snapshot-test'").fetchall()
		self.assertEqual(rows, [(25,)])


class TestBuilderPagesFilter(IntegrationTestCase):
	def setUp(self):
		self.create_table(TEST_TABLE, "referrer VARCHAR")
		self.create_table(TEST_CLICKS_TABLE, "element VARCHAR, text VARCHAR")
		self.set_home_page("")

	def tearDown(self):
		with DuckDBConnection() as db:
			db.execute(f"DROP TABLE IF EXISTS {TEST_TABLE}")
			db.execute(f"DROP TABLE IF EXISTS {TEST_CLICKS_TABLE}")

	def create_table(self, table: str, columns: str):
		with DuckDBConnection() as db:
			db.execute(
				f"CREATE OR REPLACE TABLE {table} (creation TIMESTAMP, is_unique INTEGER, path VARCHAR, {columns})"
			)

	def set_home_page(self, route: str):
		for settings in ("Builder Settings", "Website Settings"):
			home_page = frappe.db.get_single_value(settings, "home_page")
			self.addCleanup(frappe.db.set_single_value, settings, "home_page", home_page)
			frappe.db.set_single_value(settings, "home_page", route if settings == "Builder Settings" else "")

	def create_page(self, route: str, **values):
		page = frappe.get_doc(
			{"doctype": "Builder Page", "page_title": route, "route": route, "published": 1, **values}
		).insert(ignore_permissions=True)
		self.addCleanup(page.delete, ignore_permissions=True, force=True)
		return page

	def log_views(self, *paths: str, referrer: str = ""):
		with DuckDBConnection() as db:
			for path in paths:
				db.execute(f"INSERT INTO {TEST_TABLE} VALUES ('2026-01-10', 1, ?, ?)", [path, referrer])

	def log_clicks(self, *paths: str):
		with DuckDBConnection() as db:
			for path in paths:
				db.execute(
					f"INSERT INTO {TEST_CLICKS_TABLE} VALUES ('2026-01-10', 1, ?, 'cta', 'Buy')", [path]
				)

	def get_analytics(self, builder_pages_only: bool = True, **filters):
		return get_overall_analytics(
			table_name=TEST_TABLE, builder_pages_only=builder_pages_only, **DATE_RANGE, **filters
		)

	def get_counted_paths(self, **filters) -> list[str]:
		return sorted(page["route"] for page in self.get_analytics(**filters)["top_pages"])

	def get_ctr(self, **filters):
		with patch.multiple(
			"builder.builder_analytics", DUCKDB_TABLE=TEST_TABLE, CLICKS_TABLE=TEST_CLICKS_TABLE
		):
			return get_page_ctr(**DATE_RANGE, **filters)

	def test_every_figure_leaves_out_other_apps_pages(self):
		self.create_page("test-pricing")
		self.log_views("test-pricing", referrer="https://search.example.com/")
		self.log_views("test-wiki/setup", "test-wiki/setup", referrer="https://wiki.example.com/")

		analytics = self.get_analytics()
		self.assertEqual((analytics["total_views"], analytics["total_unique_views"]), (1, 1))
		self.assertEqual([row["total_page_views"] for row in analytics["data"]], [1])
		self.assertEqual([page["route"] for page in analytics["top_pages"]], ["test-pricing"])
		self.assertEqual([row["domain"] for row in analytics["top_referrers"]], ["search.example.com"])

		self.assertEqual(self.get_analytics(builder_pages_only=False)["total_views"], 3)

	def test_dynamic_routes_count_the_paths_they_serve(self):
		self.create_page("test-blog/:slug")
		self.create_page("test-v1.0/<lang>/docs")
		self.log_views("test-blog/hello", "test-blog", "test-blog/hello/comments", "my/test-blog/hello")
		self.log_views("test-v1.0/en/docs", "test-v1x0/en/docs")

		self.assertEqual(self.get_counted_paths(), ["test-blog/hello", "test-v1.0/en/docs"])

	def test_paths_are_matched_as_frappe_serves_them(self):
		self.create_page("test-über uns")
		self.log_views("test-%C3%BCber%20uns", "test-%C3%BCber%20uns/", "test-%FF")

		self.assertEqual(self.get_counted_paths(), ["test-%C3%BCber%20uns", "test-%C3%BCber%20uns/"])

	def test_site_root_counts_only_when_a_builder_page_is_the_home_page(self):
		page = self.create_page("test-home")
		self.log_views("/", "test-home")
		self.assertEqual(self.get_counted_paths(), ["test-home"])

		self.set_home_page(page.route)
		self.assertEqual(self.get_counted_paths(), ["/", "test-home"])

	def test_pages_count_once_they_were_served(self):
		self.create_page("test-draft", published=0)
		self.create_page("test-staging", published=0, staging=1)
		page = self.create_page("test-unpublished", published=0)
		page.publish()
		page.unpublish()
		self.log_views("test-draft", "test-staging", "test-unpublished")

		self.assertEqual(self.get_counted_paths(), ["test-staging", "test-unpublished"])

	def test_filter_combines_with_the_route_filter(self):
		self.create_page("test-pricing")
		self.create_page("test-about")
		self.log_views("test-pricing", "test-about", "test-wiki/pricing")

		self.assertEqual(self.get_counted_paths(route="pricing"), ["test-pricing"])

	def test_ctr_over_several_pages_leaves_out_other_apps_views(self):
		self.create_page("test-pricing")
		self.log_views("test-pricing", "test-pricing", "test-wiki/pricing", "test-wiki/pricing")
		self.log_clicks("test-pricing")

		for filters in ({}, {"route": "pricing"}):
			ctr = self.get_ctr(**filters)
			self.assertEqual((ctr["total_views"], ctr["total_clicks"], ctr["ctr"]), (2, 1, 50))
			self.assertEqual([element["route"] for element in ctr["elements"]], ["test-pricing"])

	def test_ctr_of_one_page_does_not_need_the_page_to_exist(self):
		self.log_views("test-old-route", "test-old-route")
		self.log_clicks("test-old-route")

		ctr = self.get_ctr(route="test-old-route", route_filter_type="exact")
		self.assertEqual((ctr["total_views"], ctr["total_clicks"], ctr["ctr"]), (2, 1, 50))
