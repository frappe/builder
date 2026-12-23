# Copyright (c) 2023, asdf and Contributors
# See license.txt


import importlib
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.desk.form.load import getdoc
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request
from frappe.website.serve import get_response, get_response_content
from frappe.website.utils import get_home_page

from builder.builder.component_versions import ensure_component_version
from builder.builder.doctype.builder_page.builder_page import (
	BuilderPageRenderer,
	find_page_with_path,
	get_web_pages_with_dynamic_routes,
	resolve_editor_path,
	resolve_path,
)
from builder.builder.doctype.builder_settings.builder_settings import get_website_user_home_page
from builder.builder.tests import hosting_hooks as hooks
from builder.builder.tests.hosting_hooks import hosting_hooks, no_say, refuse, refuse_every_request
from builder.utils import Block

PAGE_MODULE = "builder.builder.doctype.builder_page.builder_page"

repeater_page_data_script = """
data.update({
	"items": [
		{"name": "Item 1", "price": "$10"},
		{"name": "Item 2", "price": "$20"}
	],
	"item_group": [
		{
			"group": [
				{"name": "Item A1", "price": "$10"},
				{"name": "Item A2", "price": "$20"}
			],
		},
		{
			"group": [
				{"name": "Item B1", "price": "$15"},
				{"name": "Item B2", "price": "$25"}
			],
		}
	]
})
"""

page_data_script = """
data.update({
	"name": "John Doe",
	"color": "red",
	"padding": "20px",
	"link": "https://example.com",
	"role": "admin",
})
"""

component_data_script = """
component.update({
	"name": "John Doe",
	"name_new": "Jane Doe",
})
"""


def insert_page(route, heading):
	return frappe.get_doc(
		{
			"doctype": "Builder Page",
			"page_title": heading,
			"route": route,
			"draft_blocks": Block(
				element="div",
				originalElement="body",
				children=[Block(element="h1", innerHTML=heading)],
			).as_json(wrap_in_array=True),
		}
	).insert()


class TestBuilderPage(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		cls.page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"name": "test-page",
				"page_title": "Test Page",
				"published": 1,
				"route": "/test-page",
				"blocks": Block(
					element="div",
					originalElement="body",
					baseStyles={"background": "red", "fontFamily": "Inter"},
					customAttributes={"dir": "ltr"},
					children=[
						Block(
							element="h1",
							innerHTML="Hello World!",
							baseStyles={
								"color": "blue",
								"fontFamily": "Comic Sans MS",
								"fontWeight": "500",
							},
						)
					],
				).as_json(wrap_in_array=True),
			}
		).insert(ignore_if_duplicate=True)
		cls.page_with_dynamic_route = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Test Page Dynamic Route",
				"published": 1,
				"route": "/test-page-dynamic-route/<name>",
				"dynamic_route": 1,
				"blocks": Block(
					element="div",
					originalElement="body",
					children=[Block(element="h1", innerHTML="Dynamic Content!")],
				).as_json(wrap_in_array=True),
			}
		).insert(ignore_if_duplicate=True)

	def test_can_render(self):
		content = get_response_content("/test-page")
		self.assertTrue("Hello World!" in content)

	def test_get_preview_html_preserves_outer_request(self):
		"""get_preview_html() fakes a request via set_request(); when it runs
		synchronously inside a real web request (e.g. run_doc_method) it must not
		clobber it — doing so dropped the request's after_response and broke
		sync_database with a 500."""
		from frappe.utils import CallbackManager
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		previous = getattr(frappe.local, "request", None)
		try:
			req = Request(EnvironBuilder(path="/api/method/run_doc_method").get_environ())
			sentinel = CallbackManager()
			req.after_response = sentinel
			frappe.local.request = req

			self.page.get_preview_html()

			self.assertIs(frappe.local.request, req)
			self.assertIs(frappe.local.request.after_response, sentinel)
		finally:
			frappe.local.request = previous

	def test_get_preview_html_links_from_the_host_a_screenshot_serves(self):
		"""A screenshot serves this site's files only from get_host_url() (Frappe's Chromium
		interceptor), so the preview's <base> names that host, with or without an outer request."""
		from frappe.utils.pdf import get_host_url
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		self.assertIn(f'<base href="{get_host_url()}test-page">', self.page.get_preview_html())

		previous = getattr(frappe.local, "request", None)
		try:
			outer = EnvironBuilder(base_url="https://pages.example.com/")
			frappe.local.request = Request(outer.get_environ())
			self.assertIn('<base href="https://pages.example.com/test-page">', self.page.get_preview_html())
		finally:
			frappe.local.request = previous

	def test_get_preview_html_can_force_dark_mode(self):
		form_dict = frappe.local.form_dict

		html = self.page.get_preview_html(color_scheme="dark")

		html_tag = html[html.index("<html") :].split(">", 1)[0]
		self.assertIn('data-prefers-color-scheme="dark"', html_tag)
		self.assertIs(frappe.local.form_dict, form_dict)
		self.assertNotIn("prefers_color_scheme", frappe.form_dict)

	def test_get_preview_html_fills_a_dynamic_route_with_the_given_values(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Preview Values",
				"route": "/preview-values/<slug>",
				"page_data_script": "data.title = 'Partner ' + (frappe.form_dict.slug or 'none')",
			}
		).insert()
		form_dict = frappe.local.form_dict

		html = page.get_preview_html(route_variables={"slug": "acme"})

		self.assertIn("<title>Partner acme</title>", html)
		self.assertIs(frappe.local.form_dict, form_dict)
		self.assertNotEqual(frappe.form_dict.get("slug"), "acme")

	def test_onload(self):
		getdoc("Builder Page", self.page.name)
		self.assertEqual(frappe.response.docs[0].get("__onload").get("builder_path"), "builder")

	def test_editor_route_follows_the_current_site_builder_path(self):
		set_request(method="GET", path="/")
		for builder_path in ("builder", "studio"):
			with patch.dict(frappe.local.conf, builder_path=builder_path):
				self.assertEqual(resolve_path(builder_path), "_builder")
				self.assertEqual(resolve_path(f"{builder_path}/page/abc"), "_builder")
				self.assertEqual(frappe.form_dict.app_path, "page/abc")

		with patch.dict(frappe.local.conf, builder_path="studio"):
			self.assertIsNone(resolve_editor_path("builder/page/abc"))

	def test_blocks_can_be_saved_as_a_list(self):
		"""Callers that hand over a block tree (paste, AI writes, the API) pass a list.
		Only insert used to compact it, so updating a page threw "cannot be a list"."""
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "List Blocks",
				"blocks": [{"element": "div", "originalElement": "body", "blockId": "root"}],
			}
		).insert()
		self.assertIsInstance(page.blocks, str)

		page.blocks = [{"element": "section", "blockId": "updated"}]
		page.save()
		self.assertIsInstance(page.reload().blocks, str)
		self.assertIn("section", page.blocks)
		page.delete()

	def test_dynamic_route(self):
		from frappe.utils import get_html_for_route

		content = get_html_for_route("/test-page-dynamic-route/123")
		self.assertTrue("Dynamic Content!" in content)

	def test_publish_unpublish(self):
		self.page.unpublish()
		# An unpublished route is "not found". The rendered body varies (a site may
		# define a custom Builder 404 page via www/404.py), so assert the 404 status
		# and that the page's own content is no longer served.
		response = get_response("/test-page")
		self.assertEqual(response.status_code, 404)
		self.assertNotIn("Hello World!", frappe.safe_decode(response.get_data()))

		self.page.publish()
		content = get_response_content("/test-page")
		self.assertTrue("Hello World!" in content)

	def test_staging_page_is_served_but_kept_out_of_search(self):
		noindex = '<meta name="robots" content="noindex, nofollow">'
		page = insert_page("test-staging-page", "Staging Content")
		try:
			page.publish_to_staging()
			content = get_response_content("/test-staging-page")
			self.assertIn("Staging Content", content)
			self.assertIn(noindex, content)
			self.assertNotIn("/test-staging-page</loc>", get_response_content("/sitemap.xml"))

			page.publish()
			self.assertFalse(page.staging)
			self.assertNotIn(noindex, get_response_content("/test-staging-page"))
			self.assertIn("/test-staging-page</loc>", get_response_content("/sitemap.xml"))
		finally:
			page.delete()

	def test_sitemap_lists_only_indexable_pages(self):
		live, noindex, login_only, duplicate, not_found = pages = [
			insert_page(route, "Sitemap Content")
			for route in (
				"test-sitemap-live",
				"test-sitemap-noindex",
				"test-sitemap-login",
				"test-sitemap-duplicate",
				"404",
			)
		]
		try:
			for page in pages:
				page.publish()
			noindex.db_set("disable_indexing", 1)
			login_only.db_set("authenticated_access", 1)
			duplicate.db_set("canonical_url", "/test-sitemap-live")
			sitemap = get_response_content("/sitemap.xml")
			self.assertIn(f"/{live.route}</loc>", sitemap)
			for page in (noindex, login_only, duplicate, not_found):
				self.assertNotIn(f"/{page.route}</loc>", sitemap)
		finally:
			for page in pages:
				page.delete()

	def test_sitemap_leaves_out_the_about_and_contact_pages_a_site_turned_off(self):
		# off, they redirect; frappe's own sitemap leaves them out as well. The switch is answered, not
		# written: a commit elsewhere in this class (a client script's file write) would keep the write
		get_single_value = frappe.get_single_value
		for doctype, route in (("About Us Settings", "about"), ("Contact Us Settings", "contact")):
			for disabled in (1, 0):
				with (
					self.subTest(route=route, disabled=disabled),
					patch.object(
						frappe, "get_single_value", side_effect=switch(doctype, disabled, get_single_value)
					),
				):
					sitemap = get_response_content("/sitemap.xml")
					self.assertEqual(f"/{route}</loc>" in sitemap, not disabled)

	def test_sitemap_skips_routes_that_redirect(self):
		# plain paths and regex sources are matched separately
		source_by_route = {
			"test-sitemap-redirected": "/test-sitemap-redirected",
			"test-sitemap-moved/old": r"/test-sitemap-moved/(.*)",
		}
		pages = [insert_page(route, "Redirected Content") for route in source_by_route]
		settings = frappe.get_single("Website Settings")
		try:
			for page in pages:
				page.publish()
			for source in source_by_route.values():
				settings.append("route_redirects", {"source": source, "target": "/test-page"})
			settings.save()
			sitemap = get_response_content("/sitemap.xml")
			for route in source_by_route:
				self.assertNotIn(f"/{route}</loc>", sitemap)
		finally:
			sources = set(source_by_route.values())
			settings.route_redirects = [r for r in settings.route_redirects if r.source not in sources]
			settings.save()
			for page in pages:
				page.delete()

	def test_sitemap_judges_a_shared_route_by_the_page_it_serves(self):
		from frappe.utils import add_to_date, now_datetime

		route = "test-sitemap-shared"
		pages = [insert_page(route, heading) for heading in ("Older Content", "Newer Content")]
		try:
			for page in pages:
				page.publish()
			pages[-1].db_set({"published_at": add_to_date(now_datetime(), days=1), "disable_indexing": 1})
			self.assertNotIn(f"/{route}</loc>", get_response_content("/sitemap.xml"))
		finally:
			for page in pages:
				page.delete()

	def test_sitemap_keeps_pages_with_templated_canonical_urls(self):
		page = insert_page("test-sitemap-templated-canonical", "Canonical Content")
		try:
			page.publish()
			page.db_set("canonical_url", "{{ frappe.utils.get_url() }}/test-sitemap-templated-canonical")
			self.assertIn(f"/{page.route}</loc>", get_response_content("/sitemap.xml"))
		finally:
			page.delete()

	def test_a_templated_canonical_url_is_rendered(self):
		from frappe.utils import get_url

		page = insert_page("test-templated-canonical", "Canonical Content")
		try:
			page.publish()
			page.db_set("canonical_url", "{{ frappe.utils.get_url() }}/canonical-target")
			content = get_response_content("/test-templated-canonical")
			self.assertIn(f'<link rel="canonical" href="{get_url()}/canonical-target" />', content)
		finally:
			page.delete()

	def test_route_is_trimmed_of_whitespace(self):
		padded, blank = pages = [
			insert_page(route, "Whitespace Content") for route in (" test-route-whitespace / ", "   ")
		]
		try:
			self.assertEqual(padded.route, "test-route-whitespace")
			self.assertTrue(blank.route.startswith("pages/"))
		finally:
			for page in pages:
				page.delete()

	def test_sitemap_lists_the_home_page_at_the_site_root(self):
		from frappe.utils import get_url

		page = insert_page("test-sitemap-home", "Home Content")
		home_page = frappe.db.get_single_value("Builder Settings", "home_page")
		try:
			page.publish()
			frappe.db.set_single_value("Builder Settings", "home_page", page.route)
			sitemap = get_response_content("/sitemap.xml")
			self.assertIn(f"<loc>{get_url()}</loc>", sitemap)
			self.assertNotIn("/test-sitemap-home</loc>", sitemap)
		finally:
			frappe.db.set_single_value("Builder Settings", "home_page", home_page)
			page.delete()

	def test_unpublish_takes_a_staging_page_offline(self):
		page = insert_page("test-staging-unpublish", "Staging Content")
		try:
			page.publish_to_staging()
			page.unpublish()
			self.assertFalse(page.staging)
			self.assertEqual(get_response("/test-staging-unpublish").status_code, 404)
		finally:
			page.delete()

	def test_unpublishing_the_home_page_clears_it_from_settings(self):
		page = insert_page("test-unpublish-home", "Home Content")
		home_page = frappe.db.get_single_value("Builder Settings", "home_page")
		try:
			page.publish()
			frappe.db.set_single_value("Builder Settings", "home_page", page.route)
			page.unpublish()
			self.assertFalse(frappe.db.get_single_value("Builder Settings", "home_page"))
		finally:
			frappe.db.set_single_value("Builder Settings", "home_page", home_page)
			page.delete()

	def test_live_page_keeps_its_route_when_a_staging_page_shares_it(self):
		from frappe.utils import add_to_date, now_datetime
		from frappe.website.utils import clear_cache as clear_page_cache

		from builder.builder.doctype.builder_page.builder_page import find_page_with_path

		route = "test-shared-route"
		live = insert_page(route, "Live Content")
		staging = insert_page(route, "Staging Content")
		try:
			live.publish()
			staging.publish_to_staging()
			# a staging page that was live more recently still can't take the route
			staging.db_set("published_at", add_to_date(now_datetime(), days=1))
			find_page_with_path.clear_cache()
			clear_page_cache(route)
			self.assertIn("Live Content", get_response_content(f"/{route}"))
		finally:
			live.delete()
			staging.delete()

	def test_live_page_keeps_a_dynamic_route_when_a_staging_page_shares_it(self):
		staging = insert_page("test-shared-dynamic/<slug>", "Staging Dynamic Content")
		live = insert_page("test-shared-dynamic/<slug>", "Live Dynamic Content")
		try:
			live.publish()
			# staged last, so it is the newest: default `modified desc` ordering would serve it
			staging.publish_to_staging()
			self.assertIn("Live Dynamic Content", get_response_content("/test-shared-dynamic/any"))
		finally:
			live.delete()
			staging.delete()

	def test_number_props_keep_whole_numbers_whole(self):
		from builder.builder.doctype.builder_page.builder_page import parse_static_value

		self.assertEqual(parse_static_value("29", "number"), 29)
		self.assertIsInstance(parse_static_value(29.0, "number"), int)
		self.assertEqual(parse_static_value("2.5", "number"), 2.5)
		self.assertEqual(parse_static_value("1e23", "number"), 1e23)
		self.assertIsNone(parse_static_value("abc", "number"))

	def test_route_variables_must_be_identifiers(self):
		for route in ("test-bad-route/:my-slug", "test-bad-route/<foo:slug>"):
			self.assertRaises(frappe.ValidationError, insert_page, route, "Bad Route")

	def test_a_malformed_dynamic_route_does_not_hide_other_dynamic_pages(self):
		valid = insert_page("test-valid-dynamic/:slug", "Valid Dynamic Content")
		malformed = insert_page("test-malformed-dynamic", "Malformed")
		try:
			valid.publish()
			malformed.publish()
			# a route saved before validation existed
			malformed.db_set({"route": "test-malformed-dynamic/:my-slug", "dynamic_route": 1})
			malformed.clear_route_cache()
			set_request(method="GET", path="/test-valid-dynamic/any")
			self.assertIn("Valid Dynamic Content", get_response_content("/test-valid-dynamic/any"))
		finally:
			valid.delete()
			malformed.delete()

	def test_page_data_for_scripts_can_hold_dates_and_decimals(self):
		from datetime import date, datetime
		from decimal import Decimal
		from unittest.mock import patch

		page = insert_page("test-page-data-dates", "Dates")
		page_data = {
			"page_data": {
				"at": datetime(2026, 1, 2, 3, 4, 5),
				"on": date(2026, 1, 2),
				"price": Decimal("9.5"),
			}
		}
		try:
			page.publish()
			with patch.object(type(page), "_get_page_data", return_value=frappe._dict(page_data)):
				content = get_response_content("/test-page-data-dates")
			self.assertIn('"at": "2026-01-02 03:04:05"', content)
			self.assertIn('"on": "2026-01-02"', content)
			self.assertIn('"price": 9.5', content)
		finally:
			page.delete()

	def test_app_hooks_feed_page_data_under_the_app_name(self):
		page = insert_page("test-page-data-hook", "Hook")
		page.page_data_script = 'data.builder["title"] = "from script"'
		page.save()
		get_hooks = frappe.get_hooks

		def hooks(hook, *args, **kwargs):
			if hook == "builder_page_data":
				return [f"{__name__}.get_app_page_data"] if kwargs.get("app_name") == "builder" else []
			return get_hooks(hook, *args, **kwargs)

		try:
			with patch("frappe.get_hooks", side_effect=hooks):
				data = page.get_page_data()
			self.assertEqual(data.builder["page_id"], page.name)
			self.assertEqual(data.builder["title"], "from script")
			self.assertNotIn("page_id", data)
			# the editor fetches it with run_doc_method
			page.is_whitelisted("get_page_data")
		finally:
			page.delete()

	def test_the_editor_hears_why_a_page_data_script_failed(self):
		page = insert_page("test-page-data-broken", "Broken")
		page.page_data_script = "data.title = 'ok'\ndata.items = undefined_name_xyz"
		page.save()
		try:
			frappe.local.message_log = []
			with self.assertRaises(NameError):
				page.get_page_data()
			messages = [m["message"] for m in frappe.local.message_log]
			self.assertEqual(messages, ["NameError on line 2: name 'undefined_name_xyz' is not defined"])

			# a visitor's render fails as before, with no message of the script's
			frappe.local.message_log = []
			with self.assertRaises(NameError):
				page._get_page_data(for_render=True)
			self.assertEqual(frappe.local.message_log, [])
		finally:
			frappe.local.message_log = []
			page.delete()

	def test_page_data_script_can_set_the_page_language(self):
		page = insert_page("test-page-language", "Language")
		page.page_data_script = 'data.language = "ar"'
		page.save()
		try:
			page.publish()
			content = get_response_content("/test-page-language")
			self.assertIn('<html lang="ar"', content)
		finally:
			page.delete()

	def test_live_page_cannot_move_to_staging(self):
		page = insert_page("test-live-to-staging", "Live Content")
		try:
			page.publish()
			self.assertRaises(frappe.ValidationError, page.publish_to_staging)
			self.assertTrue(page.reload().published)
		finally:
			page.delete()

	def test_mark_as_staging_moves_a_live_page_and_keeps_its_draft(self):
		noindex = '<meta name="robots" content="noindex, nofollow">'
		page = insert_page("test-mark-as-staging", "Live Content")
		try:
			page.publish()
			page.db_set("draft_blocks", page.blocks)
			page.reload().mark_as_staging()
			self.assertFalse(page.published)
			self.assertTrue(page.staging)
			self.assertTrue(page.draft_blocks)
			self.assertIn(noindex, get_response_content("/test-mark-as-staging"))
			self.assertRaises(frappe.ValidationError, page.mark_as_staging)
		finally:
			page.delete()

	def test_client_script(self):
		client_script_js = frappe.get_doc(
			{
				"doctype": "Builder Client Script",
				"script_type": "JavaScript",
				"script": 'console.log("Test");',
			}
		).insert()

		client_script_css = frappe.get_doc(
			{
				"doctype": "Builder Client Script",
				"script_type": "CSS",
				"script": "body { background-color: red; }",
			}
		).insert()

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Client Script Test",
				"published": 1,
				"route": "/client-script-test",
				"blocks": Block(
					element="div",
					originalElement="body",
				).as_json(wrap_in_array=True),
			}
		).insert()

		client_script_js_row = frappe.get_doc(
			{
				"doctype": "Builder Page Client Script",
				"parent": page.name,
				"builder_script": client_script_js.name,
				"parenttype": "Builder Page",
				"parentfield": "client_scripts",
			}
		).insert()

		client_script_css_row = frappe.get_doc(
			{
				"doctype": "Builder Page Client Script",
				"parent": page.name,
				"builder_script": client_script_css.name,
				"parenttype": "Builder Page",
				"parentfield": "client_scripts",
			}
		).insert()

		try:
			content = get_response_content("/client-script-test")
			self.assertTrue(
				client_script_js.public_url in get_html_for(content, "attribute", "src", list_all=True)
			)
			self.assertTrue(
				client_script_css.public_url in get_html_for(content, "attribute", "href", list_all=True)
			)
		finally:
			client_script_js_row.delete()
			client_script_css_row.delete()
			page.delete()
			client_script_js.delete()
			client_script_css.delete()

	def test_dynamic_values(self):
		body = Block(
			element="div",
			originalElement="body",
		)
		header = Block(element="h1", innerHTML="Hello")
		sub_header = Block(element="h2", innerHTML="Content")
		link = Block(element="a", innerHTML="Link")

		header.set_dynamic_value("name", "key", "innerHTML")

		sub_header.set_dynamic_value("color", "style", "color")
		sub_header.set_dynamic_value("padding", "style", "padding")

		link.set_dynamic_value("link", "attribute", "href")
		custom_attr_block = Block(element="div", customAttributes={"data-role": "guest"})
		custom_attr_block.set_dynamic_value("role", "attribute", "data-role")
		body.attach_children(header, sub_header, link, custom_attr_block)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dynamic Values Test",
				"published": 1,
				"route": "/dynamic-values-test",
				"page_data_script": page_data_script,
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dynamic-values-test")
			self.assertTrue("John Doe" in get_html_for(content, "tag", "h1"))
			self.assertTrue("color: red;padding: 20px;" in get_html_for(content, "tag", "h2"))
			self.assertTrue('href="https://example.com"' in get_html_for(content, "tag", "a"))
			self.assertEqual("admin", get_html_for(content, "attribute", "data-role"))
		finally:
			page.delete()

	def dotted_key_blocks(self):
		body = Block(element="div", originalElement="body")
		heading = Block(element="h1", innerHTML="Fallback title")
		heading.set_dynamic_value("hero.title", "key", "innerHTML")
		link = Block(element="a", innerHTML="Link", attributes={"href": "/fallback"})
		link.set_dynamic_value("hero.link", "attribute", "href")
		note = Block(element="p", innerHTML="Only with hero")
		note.visibilityCondition = {"key": "hero.show", "comesFrom": "dataScript"}
		body.attach_children(heading, link, note)
		return body

	def test_dotted_keys_without_their_root_fall_back(self):
		"""Blocks pasted from another page keep bindings like `hero.title`. A page whose
		data script does not define `hero` must render the fallbacks, not fail."""
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dotted Keys Fallback Test",
				"published": 1,
				"route": "/dotted-keys-fallback-test",
				"blocks": self.dotted_key_blocks().as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dotted-keys-fallback-test")
			self.assertEqual("Fallback title", get_html_for(content, "tag", "h1", only_content=True))
			self.assertIn('href="/fallback"', get_html_for(content, "tag", "a"))
			self.assertNotIn("Only with hero", content)
		finally:
			page.delete()

	def test_dotted_keys_resolve_from_page_data(self):
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dotted Keys Test",
				"published": 1,
				"route": "/dotted-keys-test",
				"page_data_script": (
					'data.update({"hero": {"title": "Real title", "link": "https://example.com", "show": True}})'
				),
				"blocks": self.dotted_key_blocks().as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dotted-keys-test")
			self.assertEqual("Real title", get_html_for(content, "tag", "h1", only_content=True))
			self.assertIn('href="https://example.com"', get_html_for(content, "tag", "a"))
			self.assertIn("Only with hero", content)
		finally:
			page.delete()

	def test_dotted_keys_read_attributes_of_non_mapping_values(self):
		body = Block(element="div", originalElement="body")
		year = Block(element="h1", innerHTML="No year")
		year.set_dynamic_value("post.creation.year", "key", "innerHTML")
		text_root = Block(element="h2", innerHTML="Fallback")
		text_root.set_dynamic_value("tagline.title", "key", "innerHTML")
		body.attach_children(year, text_root)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dotted Attribute Keys Test",
				"published": 1,
				"route": "/dotted-attribute-keys-test",
				"page_data_script": (
					'post = frappe.db.get_all("Builder Page", fields=["creation"], '
					'filters={"page_title": "Dotted Attribute Keys Test"})[0]\n'
					'data.update({"post": post, "tagline": "Plain"})'
				),
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dotted-attribute-keys-test")
			year = str(frappe.utils.get_datetime(page.creation).year)
			self.assertEqual(year, get_html_for(content, "tag", "h1", only_content=True))
			self.assertEqual("Fallback", get_html_for(content, "tag", "h2", only_content=True))
		finally:
			page.delete()

	def component_with_dynamic_title(self, key):
		prop = {
			"label": "Title",
			"isStandard": True,
			"isDynamic": False,
			"isPassedDown": False,
			"comesFrom": None,
			"value": "Default Title",
			"propOptions": {
				"isRequired": False,
				"type": "string",
				"options": {"defaultValue": "Default Title"},
			},
		}
		root = Block(
			element="div", blockId="dynamic-prop-root", clientScript={"js": "void 0;"}, props={"title": prop}
		)
		component = frappe.get_doc({"doctype": "Builder Component", "block": root.as_json()}).insert()
		instance = Block(
			extendedFromComponent=component.name,
			props={"title": {**prop, "isDynamic": True, "comesFrom": "dataScript", "value": key}},
		)
		return component, instance

	def test_dynamic_prop_without_its_root_uses_the_default(self):
		component, instance = self.component_with_dynamic_title("hero.title")
		body = Block(element="div", originalElement="body")
		body.attach_children(instance)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dynamic Prop Fallback Test",
				"published": 1,
				"route": "/dynamic-prop-fallback-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dynamic-prop-fallback-test")
			self.assertIn('"title": "Default Title"', content)
		finally:
			page.delete()
			component.delete()

	def test_dynamic_prop_resolves_from_page_data(self):
		component, instance = self.component_with_dynamic_title("hero.title")
		body = Block(element="div", originalElement="body")
		body.attach_children(instance)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dynamic Prop Test",
				"published": 1,
				"route": "/dynamic-prop-test",
				"page_data_script": 'data.update({"hero": {"title": "Real title"}})',
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dynamic-prop-test")
			self.assertIn('"title": "Real title"', content)
		finally:
			page.delete()
			component.delete()

	def test_dynamic_prop_keeps_an_empty_object(self):
		component, instance = self.component_with_dynamic_title("hero.meta")
		body = Block(element="div", originalElement="body")
		body.attach_children(instance)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dynamic Prop Empty Object Test",
				"published": 1,
				"route": "/dynamic-prop-empty-object-test",
				"page_data_script": 'data.update({"hero": {"meta": {}}})',
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dynamic-prop-empty-object-test")
			self.assertIn('"title": {}', content)
		finally:
			page.delete()
			component.delete()

	def test_repeater_block_dynamic_values(self):
		body = Block(
			element="div",
			originalElement="body",
		)
		repeater_block = Block(element="div", isRepeaterBlock=True)
		wrapper_div = Block(element="div")
		item_name = Block(element="h2")
		item_price = Block(element="span")

		repeater_block.attach_data_key("items", "dataKey")
		item_name.set_dynamic_value("name", "key", "innerHTML")
		item_price.set_dynamic_value("price", "key", "innerHTML")

		wrapper_div.attach_children(item_name, item_price)
		repeater_block.attach_children(wrapper_div)
		body.attach_children(repeater_block)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Repeater Block Test",
				"published": 1,
				"route": "/repeater-block-test",
				"page_data_script": repeater_page_data_script,
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/repeater-block-test")
			self.assertTrue("Item 1" in get_html_for(content, "tag", "h2"))
			self.assertTrue("$10" in get_html_for(content, "tag", "span"))
			self.assertTrue("Item 2" in get_html_for(content, "tag", "h2", index=1))
			self.assertTrue("$20" in get_html_for(content, "tag", "span", index=1))

		finally:
			page.delete()

	def test_repeater_with_malformed_data_key_renders_empty(self):
		# A corrupt dataKey.key (e.g. an array stringified to "[object Object],...") must
		# not crash the page render with an invalid-Jinja error — the repeater should just
		# render no rows.
		body = Block(element="div", originalElement="body")
		repeater_block = Block(element="div", isRepeaterBlock=True)
		item_name = Block(element="h2")

		repeater_block.attach_data_key("[object Object],[object Object]", "innerHTML")
		item_name.set_dynamic_value("name", "key", "innerHTML")

		repeater_block.attach_children(item_name)
		body.attach_children(repeater_block)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Malformed Repeater Test",
				"published": 1,
				"route": "/malformed-repeater-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/malformed-repeater-test")
			self.assertIn("Malformed Repeater Test", content)  # page rendered, no 500
			self.assertNotIn("[object Object]", content)
			self.assertNotIn("key_invalid", content)
		finally:
			page.delete()

	def test_repeater_block_with_empty_data_key(self):
		"""A repeater with an empty data key must render as a plain container.
		An empty key compiles to `{% for key_ in ( or {}) %}`, a Jinja syntax
		error that 417s the whole page."""
		body = Block(element="div", originalElement="body")
		repeater_block = Block(element="div", isRepeaterBlock=True)
		heading = Block(element="h2", innerHTML="Static child")

		repeater_block.attach_data_key("", "dataKey")
		repeater_block.attach_children(heading)
		body.attach_children(repeater_block)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Empty Repeater Test",
				"published": 1,
				"route": "/empty-repeater-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/empty-repeater-test")
			self.assertTrue("Static child" in get_html_for(content, "tag", "h2"))
		finally:
			page.delete()

	def test_duplicate_binding_does_not_leak_jinja(self):
		"""A block recording the same binding in BOTH dataKey and dynamicValues must not
		wrap the placeholder twice. Double-wrapping nests the expression inside its own
		fallback (`{{ ... else '{{ ... }}' }}`), which leaks the raw Jinja to the page for
		values that are None (falsy and not in ['', 0])."""
		body = Block(element="div", originalElement="body")
		repeater = Block(element="div", isRepeaterBlock=True)
		repeater.attach_data_key("stories", "dataKey")

		industry = Block(element="h2", innerHTML="FALLBACK")
		# same industry -> innerHTML binding recorded in both places (regression trigger)
		industry.set_dynamic_value("industry", "key", "innerHTML")
		industry.attach_data_key("industry", "innerHTML", type="key")

		repeater.attach_children(industry)
		body.attach_children(repeater)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Duplicate Binding Test",
				"published": 1,
				"route": "/duplicate-binding-test",
				"page_data_script": 'data.update({"stories": [{"industry": "Real Estate"}, {"industry": None}]})',
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/duplicate-binding-test")
			# the raw expression must never leak to the rendered page
			self.assertNotIn("{{", content)
			self.assertNotIn("get('industry'", content)
			# story with a value renders it; the None story falls back
			self.assertEqual("Real Estate", get_html_for(content, "tag", "h2", only_content=True))
			self.assertEqual("FALLBACK", get_html_for(content, "tag", "h2", index=1, only_content=True))
		finally:
			page.delete()

	def test_duplicate_binding_deduped_in_placeholders(self):
		"""set_dynamic_content_placeholders should apply a (property, type) binding once
		even when it appears in both dataKey and dynamicValues, producing a single
		placeholder rather than one nested inside its own fallback."""
		from builder.builder.doctype.builder_page.builder_page import set_dynamic_content_placeholders

		block = {
			"innerHTML": "FALLBACK",
			"dataKey": {"key": "industry", "property": "innerHTML", "type": "key"},
			"dynamicValues": [
				{"key": "industry", "property": "innerHTML", "type": "key", "comesFrom": "dataScript"}
			],
		}
		set_dynamic_content_placeholders(block, {"key": "key_stories", "comesFrom": "dataScript"})

		self.assertEqual(block["innerHTML"].count("{{"), 1)
		self.assertNotIn("else '{{", block["innerHTML"])

	def test_a_fallback_ending_in_a_backslash_stays_a_string(self):
		"""A binding's fallback is the block's own value in a single-quoted Jinja literal: a backslash at its
		end must not escape the closing quote, or the text after it runs as Jinja (seen reading the database
		from a block's innerHTML, through the renderer's own {{)"""
		from frappe.utils.jinja import render_template

		from builder.builder.doctype.builder_page.builder_page import get_block_html

		block = {
			"blockId": "fallback",
			"element": "div",
			"attributes": {"title": "A\\"},
			"dynamicValues": [{"type": "attribute", "property": "title", "key": "k", "comesFrom": "props"}],
			"innerHTML": "' ~ (7*7) }}",
		}
		content = get_block_html([block])[0]
		rendered = render_template(content, {"props": {}})

		self.assertNotIn("49", rendered)
		self.assertIn('title="A\\"', rendered)
		self.assertIn("' ~ (7*7) }}", rendered)

	def test_a_dynamic_prop_default_with_a_backslash_or_quote_stays_a_string(self):
		"""A dynamic prop's default is a Jinja literal of its own type (to_jinja_literal), not a value through
		escape_single_quotes: a backslash at its end, or a quote in it, must still leave it a string that reads
		back as itself, or the props after it run as Jinja"""
		from frappe.utils.jinja import render_template

		from builder.builder.doctype.builder_page.builder_page import get_block_html

		def dynamic_prop(default):
			return {
				"isStandard": True,
				"isDynamic": True,
				"comesFrom": "props",
				"value": "missing",
				"propOptions": {"type": "string", "options": {"defaultValue": default}},
			}

		after = "' ~ (7*7) ~ '"
		for default in ("A\\", "it's\\", "a\"b'c\\"):
			with self.subTest(default=default):
				block = {
					"blockId": "default",
					"element": "div",
					"props": {"label": dynamic_prop(default), "after": dynamic_prop(after)},
					"innerHTML": "{{ props.label }}|{{ props.after }}",
				}
				rendered = render_template(get_block_html([block])[0], {"props": {}})

				self.assertIn(f"{default}|{after}", rendered)
				self.assertNotIn("49", rendered)

	def test_a_dynamic_prop_default_renders_as_its_own_type(self):
		"""With nothing bound, a dynamic prop falls back to its default as a literal of the prop's type. A false or 0
		default prints as itself (its quoted fallback used to print nothing) and still keeps a block it is the
		visibility condition of hidden; a true, non-zero number or object default, which the quoted fallback could
		not take, renders instead of failing the page"""
		from frappe.utils.jinja import render_template

		from builder.builder.doctype.builder_page.builder_page import get_block_html

		def dynamic_prop(prop_type, default):
			return {
				"isStandard": True,
				"isDynamic": True,
				"comesFrom": "props",
				"value": "missing",
				"propOptions": {"type": prop_type, "options": {"defaultValue": default}},
			}

		def render(prop_type, default, html):
			badge = {
				"blockId": "badge",
				"element": "span",
				"props": {"value": dynamic_prop(prop_type, default)},
				"visibilityCondition": {"key": "value", "comesFrom": "props"},
				"innerHTML": "badge",
			}
			block = {
				"blockId": "default",
				"element": "div",
				"props": {"value": dynamic_prop(prop_type, default)},
				"innerHTML": html,
				"children": [badge],
			}
			return render_template(get_block_html([block])[0], {"props": {}})

		for prop_type, default, html, shown, badge in (
			("boolean", False, "[{{ props.value }}]", "[False]", False),
			("boolean", "false", "[{{ props.value }}]", "[False]", False),
			("number", "0", "[{{ props.value }}]", "[0]", False),
			("boolean", "true", "[{{ props.value }}]", "[True]", True),
			("number", "5", "[{{ props.value }}]", "[5]", True),
			("object", '{"label": "Home"}', "[{{ props.value.label }}]", "[Home]", True),
		):
			with self.subTest(prop_type=prop_type, default=default):
				rendered = render(prop_type, default, html)

				self.assertIn(shown, rendered)
				self.assertEqual(badge, "badge" in rendered)

	def test_dynamic_value_wins_over_data_key(self):
		"""dataKey is the legacy home for a binding. When both record the same (property, type)
		with different keys, the dynamicValues key resolves first and dataKey stays behind it as a
		fallback, the order the canvas resolves them in."""
		from builder.builder.doctype.builder_page.builder_page import set_dynamic_content_placeholders

		block = {
			"innerHTML": "FALLBACK",
			"dataKey": {"key": "industry", "property": "innerHTML", "type": "key"},
			"dynamicValues": [
				{"key": "sector", "property": "innerHTML", "type": "key", "comesFrom": "dataScript"}
			],
		}
		set_dynamic_content_placeholders(block, {"key": "key_stories", "comesFrom": "dataScript"})

		html = block["innerHTML"]
		self.assertEqual(html.count("{{"), 1)
		self.assertNotIn("else '{{", html)
		self.assertLess(html.index("sector"), html.index("industry"))

	def test_data_key_is_fallback_when_dynamic_value_is_unresolved(self):
		"""With both fields bound to the same property, an unresolved dynamicValues key falls back to
		the legacy dataKey before falling back to the static content."""
		body = Block(element="div", originalElement="body")
		repeater = Block(element="div", isRepeaterBlock=True)
		repeater.attach_data_key("stories", "dataKey")

		industry = Block(element="h2", innerHTML="FALLBACK")
		industry.attach_data_key("industry", "innerHTML", type="key")
		industry.set_dynamic_value("sector", "key", "innerHTML")

		repeater.attach_children(industry)
		body.attach_children(repeater)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Legacy Fallback Test",
				"published": 1,
				"route": "/legacy-fallback-test",
				"page_data_script": 'data.update({"stories": [{"sector": "Retail", "industry": "Real Estate"}, {"industry": "Real Estate"}, {}]})',
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/legacy-fallback-test")
			self.assertNotIn("{{", content)
			# dynamicValues wins, then the legacy dataKey, then the static content
			self.assertEqual("Retail", get_html_for(content, "tag", "h2", only_content=True))
			self.assertEqual("Real Estate", get_html_for(content, "tag", "h2", index=1, only_content=True))
			self.assertEqual("FALLBACK", get_html_for(content, "tag", "h2", index=2, only_content=True))
		finally:
			page.delete()

	def test_component_dynamic_values(self):
		"Test dynamic values in component with and without overrides"
		component_root = Block(element="div", blockId="comp-block-1")
		component_header = Block(element="h1", blockId="comp-block-1-1", innerHTML="Fallback Content")

		component_header.set_dynamic_value("name", "key", "innerHTML", "componentData")
		component_root.attach_children(component_header)
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
				"component_data_script": component_data_script,
			}
		).insert()

		body = Block(
			element="div",
			originalElement="body",
		)
		component_root_copy = Block(extendedFromComponent=component.name)
		component_header_copy = Block(isChildOfComponent=component.name, referenceBlockId="comp-block-1-1")

		component_root_copy.attach_children(component_header_copy)
		body.attach_children(component_root_copy)

		# Using a component with dynamic values without any overrides
		page_with_component_no_overrides = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Component Dynamic Values Test",
				"published": 1,
				"route": "/component-dynamic-values-test-no-overrides",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		# Using a component with dynamic values with valid overrides to the dynamic values
		component_header_copy.set_dynamic_value("name_new", "key", "innerHTML", "componentData")

		page_with_component_having_overrides = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Component Dynamic Values Test",
				"published": 1,
				"route": "/component-dynamic-values-test-with-overrides",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		# Using a component with dynamic values with invalid overrides to the dynamic values
		component_header_copy.clear_dynamic_values()
		component_header_copy.set_dynamic_value("non_existent_key", "key", "innerHTML", "componentData")

		page_with_component_having_bad_overrides = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Component Dynamic Values Test",
				"published": 1,
				"route": "/component-dynamic-values-test-with-bad-overrides",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content_with_no_overrides = get_response_content("/component-dynamic-values-test-no-overrides")
			content_with_overrides = get_response_content("/component-dynamic-values-test-with-overrides")
			content_with_bad_overrides = get_response_content(
				"/component-dynamic-values-test-with-bad-overrides"
			)
			self.assertEqual(
				"John Doe", get_html_for(content_with_no_overrides, "tag", "h1", only_content=True)
			)
			self.assertEqual("Jane Doe", get_html_for(content_with_overrides, "tag", "h1", only_content=True))
			self.assertEqual(
				"Fallback Content", get_html_for(content_with_bad_overrides, "tag", "h1", only_content=True)
			)
		finally:
			page_with_component_no_overrides.delete()
			page_with_component_having_overrides.delete()
			page_with_component_having_bad_overrides.delete()
			component.delete()

	def test_visibility_condition_from_page_data(self):
		body = Block(
			element="div",
			originalElement="body",
		)
		header = Block(element="h1", innerHTML="Visible Header H1")
		hidden_header = Block(element="h2", innerHTML="Hidden Header H2")
		hidden_header_h3 = Block(element="h3", innerHTML="Hidden Header H3")
		header_h4 = Block(element="h4", innerHTML="Header H4")
		header_h5 = Block(element="h5", innerHTML="Header H5")

		header.visibilityCondition = {"key": "is_header_visible", "comesFrom": "dataScript"}
		hidden_header.visibilityCondition = {"key": "is_hidden_header_visible", "comesFrom": "dataScript"}
		hidden_header_h3.visibilityCondition = "is_hidden_header_visible"  # legacy
		header_h4.visibilityCondition = ""
		header_h5.visibilityCondition = {"key": "", "comesFrom": "dataScript"}

		body.attach_children(header, hidden_header, hidden_header_h3, header_h4, header_h5)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Visibility Key Test",
				"published": 1,
				"route": "/visibility-key-test",
				"page_data_script": 'data.update({"is_header_visible": True,"is_hidden_header_visible": False})',
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()
		try:
			content = get_response_content("/visibility-key-test")
			self.assertTrue("Visible Header H1" in get_html_for(content, "tag", "h1"))
			self.assertFalse("Hidden Header H2" in get_html_for(content, "tag", "h2"))
			self.assertFalse("Hidden Header H3" in get_html_for(content, "tag", "h3"))
			self.assertTrue("Header H4" in get_html_for(content, "tag", "h4"))
			self.assertTrue("Header H5" in get_html_for(content, "tag", "h5"))
		finally:
			page.delete()

	def test_redirect_from_page_data_script(self):
		body = Block(element="div", originalElement="body")
		body.attach_children(Block(element="h1", innerHTML="Should not render"))

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Redirect Test",
				"published": 1,
				"route": "/redirect-test",
				"page_data_script": 'redirect("/login", 302)',
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()
		try:
			response = get_response("/redirect-test")
			self.assertEqual(response.status_code, 302)
			self.assertEqual(response.headers.get("Location"), "/login")

			self.assertEqual(page.get_page_data(), {})
		finally:
			frappe.local.flags.redirect_location = None
			page.delete()

	def test_component_client_script(self):
		component_root = Block(element="div", blockId="comp-root")
		component_content = Block(element="h4", blockId="comp-content", innerHTML="Component Content")
		block_javascript = 'this.innerHTML = "</script><p>Component Script</p>";'
		block_css = 'h4::after { content: "</style><p>Component Style</p>"; }'
		component_root.clientScript = {"js": block_javascript, "css": block_css}
		component_root.attach_children(component_content)
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
			}
		).insert()

		body = Block(
			element="div",
			originalElement="body",
		)
		component_root_copy = Block(extendedFromComponent=component.name)
		component_content_copy = Block(
			isChildOfComponent=component.name,
			referenceBlockId="comp-content",
		)
		component_root_copy.attach_children(component_content_copy)
		body.attach_children(component_root_copy)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Component Client Script Test",
				"published": 1,
				"route": "/component-client-script-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/component-client-script-test")
			self.assertNotIn(block_javascript, content)
			self.assertNotIn(block_css, content)
			self.assertIn(r"<\/script><p>Component Script</p>", content)
			self.assertIn(r"<\/style><p>Component Style</p>", content)
		finally:
			page.delete()
			component.delete()

	def test_component_client_script_receives_context(self):
		component_data_for_script = """
component.update({
	"component_data": {"greeting": "hello from component data"},
})
"""
		component_root = Block(
			element="div",
			blockId="script-root",
			clientScript={"js": 'this.dataset.received = "ok";'},
			props={
				"title": {
					"label": "Title",
					"isStandard": True,
					"isDynamic": False,
					"isPassedDown": True,
					"comesFrom": None,
					"value": "Default Title",
					"propOptions": {
						"isRequired": False,
						"type": "string",
						"options": {"defaultValue": "Default Title"},
					},
				},
			},
		)
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
				"component_data_script": component_data_for_script,
			}
		).insert()

		body = Block(element="div", originalElement="body")
		component_root_copy = Block(
			extendedFromComponent=component.name,
			props={
				"title": {
					"label": "Title",
					"isStandard": True,
					"isDynamic": False,
					"isPassedDown": True,
					"comesFrom": None,
					"value": "Overridden Title",
					"propOptions": {
						"isRequired": False,
						"type": "string",
						"options": {"defaultValue": "Default Title"},
					},
				},
			},
		)
		body.attach_children(component_root_copy)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Component Client Script Args Test",
				"published": 1,
				"route": "/component-client-script-args-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/component-client-script-args-test")
			self.assertIn("component_data, props", content)
			self.assertIn('"greeting": "hello from component data"', content)
			self.assertIn('"title": "Overridden Title"', content)
			self.assertNotIn("/assets/builder/js/reactivity.js", content)
			self.assertRegex(
				content,
				r"client_script_[a-z0-9_]+\)\.call\("
				r"document\.querySelector\('\[data-block-uid=\"[^\"]+\"\]'\), "
				r'\{[^}]*"greeting": "hello from component data"[^}]*\}, '
				r'\{[^}]*"title": "Overridden Title"[^}]*\}\)',
			)
		finally:
			page.delete()
			component.delete()

	def test_block_client_script_is_registered_once_and_invoked_per_block(self):
		javascript = 'this.dataset.message = "</script>Block Script";'
		css = 'span::after { content: "</style>Block Style"; }'
		body = Block(element="div", originalElement="body")
		for block_id in ("script-block-one", "script-block-two"):
			body.attach_children(
				Block(
					element="div",
					blockId=block_id,
					clientScript={"js": javascript, "css": css},
				)
			)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Block Client Script Test",
				"published": 1,
				"route": "/block-client-script-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/block-client-script-test")
			self.assertNotIn(javascript, content)
			self.assertNotIn(css, content)
			self.assertIn(r"<\/script>Block Script", content)
			self.assertIn(r"<\/style>Block Style", content)
			self.assertEqual(content.count("async function client_script_"), 1)
			self.assertEqual(content.count(").call(document.querySelector"), 2)
		finally:
			page.delete()

	def test_legacy_block_client_script_fallback(self):
		javascript = 'this.dataset.legacy = "supported";'
		legacy_block = Block(element="div", blockId="legacy-script-block").as_dict()
		legacy_block.pop("clientScript")
		legacy_block["blockClientScript"] = javascript
		body = Block(element="div", originalElement="body").as_dict()
		body["children"] = [legacy_block]

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Legacy Block Client Script Test",
				"published": 1,
				"route": "/legacy-block-client-script-test",
				"blocks": frappe.as_json([body]),
			}
		).insert()

		try:
			content = get_response_content("/legacy-block-client-script-test")
			self.assertIn(javascript, content)
		finally:
			page.delete()

		normalized_block = Block(blockClientScript=javascript).as_dict()
		self.assertEqual(normalized_block["clientScript"], {"js": javascript})
		self.assertNotIn("blockClientScript", normalized_block)

	def test_block_template_root_props(self):
		template_root = Block(
			element="section",
			blockId="template-props-root",
			props={
				"title": {
					"label": "Title",
					"isStandard": True,
					"isDynamic": False,
					"isPassedDown": True,
					"comesFrom": None,
					"value": None,
					"propOptions": {
						"isRequired": False,
						"type": "string",
						"options": {"defaultValue": "Template Title"},
					},
				}
			},
		)
		title = Block(element="h2", blockId="template-title", innerHTML="Fallback")
		title.set_dynamic_value("title", "key", "innerHTML", "props")
		template_root.attach_children(title)
		body = Block(element="div", originalElement="body")
		body.attach_children(template_root)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Block Template Props Test",
				"published": 1,
				"route": "/block-template-props-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/block-template-props-test")
			self.assertEqual("Template Title", get_html_for(content, "tag", "h2", only_content=True))
		finally:
			page.delete()

	def test_component_data_uses_root_prop_defaults(self):
		from builder.builder.doctype.builder_component.builder_component import get_component_data

		component_root = Block(
			element="div",
			props={
				"title": {
					"isStandard": True,
					"value": None,
					"propOptions": {
						"type": "string",
						"options": {"defaultValue": "Default Title"},
					},
				}
			},
		)
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
				"component_data_script": 'component["title"] = props.title',
			}
		).insert()

		try:
			self.assertEqual(get_component_data(component.name), {"title": "Default Title"})
		finally:
			component.delete()

	def test_pinned_component_version_keeps_block_client_script(self):
		old_script = 'this.dataset.version = "old";'
		new_script = 'this.dataset.version = "new";'
		component_root = Block(
			element="div",
			blockId="pinned-script-root",
			clientScript={"js": old_script},
			props={
				"title": {
					"isStandard": True,
					"isPassedDown": True,
					"value": "Pinned Prop Old",
				}
			},
		)
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
			}
		).insert()
		pinned_version = ensure_component_version(component.name)

		component_root.clientScript = {"js": new_script}
		component_root.props["title"]["value"] = "Pinned Prop New"
		frappe.db.set_value(
			"Builder Component",
			component.name,
			"block",
			component_root.as_json(),
			update_modified=False,
		)
		frappe.clear_document_cache("Builder Component", component.name)

		body = Block(element="div", originalElement="body")
		body.attach_children(
			Block(
				extendedFromComponent=component.name,
				componentVersion=pinned_version,
			)
		)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Pinned Block Client Script Test",
				"published": 1,
				"route": "/pinned-block-client-script-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/pinned-block-client-script-test")
			self.assertIn(old_script, content)
			self.assertNotIn(new_script, content)
			self.assertIn("Pinned Prop Old", content)
			self.assertNotIn("Pinned Prop New", content)
		finally:
			page.delete()
			component.delete()
			frappe.db.delete(
				"Builder Snapshot",
				{"reference_doctype": "Builder Component", "reference_name": component.name},
			)

	def test_component_props(self):
		component_root = Block(element="div", blockId="wrapper-block")
		content_static_prop = Block(
			blockId="static-content", element="h4", innerHTML="Component Props Content"
		)
		content_dynamic_prop = Block(
			blockId="dynamic-content", element="h4", innerHTML="Component Props Content"
		)
		content_last_name = Block(
			blockId="last-name-content", element="h4", innerHTML="Component Props Content"
		)
		content_fallback = Block(
			blockId="fallback-content", element="h4", innerHTML="Component Props Content"
		)

		content_static_prop.set_dynamic_value("first_name", "key", "innerHTML", "props")
		content_dynamic_prop.set_dynamic_value("name", "key", "innerHTML", "componentData")
		content_last_name.set_dynamic_value("last_name", "key", "innerHTML", "props")
		content_fallback.set_dynamic_value("middle_name", "key", "innerHTML", "props")

		component_root.attach_children(
			content_static_prop, content_dynamic_prop, content_last_name, content_fallback
		)
		component_root.props = {
			"first_name": {
				"label": "First Name",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": "John",
				"propOptions": {
					"isRequired": False,
					"type": "string",
					"options": {"defaultValue": ""},
				},
			},
			"last_name": {
				"label": "Last Name",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": "Doe",
				"propOptions": {
					"isRequired": False,
					"type": "string",
					"options": {"defaultValue": ""},
				},
			},
		}
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
				"component_data_script": component_data_script,
			}
		).insert()

		body = Block(
			element="div",
			originalElement="body",
		)
		component_root_copy = Block(extendedFromComponent=component.name)
		content_static_copy = Block(isChildOfComponent=component.name, referenceBlockId="static-content")
		content_dynamic_copy = Block(isChildOfComponent=component.name, referenceBlockId="dynamic-content")
		content_last_name_copy = Block(
			isChildOfComponent=component.name, referenceBlockId="last-name-content"
		)
		content_fallback_copy = Block(isChildOfComponent=component.name, referenceBlockId="fallback-content")
		component_root_copy.attach_children(
			content_static_copy,
			content_dynamic_copy,
			content_last_name_copy,
			content_fallback_copy,
		)
		body.attach_children(component_root_copy)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Component Props Test",
				"published": 1,
				"route": "/component-props-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/component-props-test")
			self.assertEqual("John", get_html_for(content, "tag", "h4", only_content=True))
			self.assertEqual("John Doe", get_html_for(content, "tag", "h4", index=1, only_content=True))
			self.assertEqual("Doe", get_html_for(content, "tag", "h4", index=2, only_content=True))
			self.assertEqual(
				"Component Props Content", get_html_for(content, "tag", "h4", index=3, only_content=True)
			)
		finally:
			page.delete()
			component.delete()

	def test_std_props(self):
		component_root = Block(
			blockId="header-block",
			element="header",
			blockName="header",
		)

		component_title_block = Block(blockId="title-block", element="h1", innerHTML="Header Title")
		component_title_block.set_dynamic_value("title", "key", "innerHTML", "props")

		component_age_block = Block(blockId="age-block", element="h4", innerHTML="Age")
		component_age_block.set_dynamic_value("age", "key", "innerHTML", "props")

		component_badge_block = Block(blockId="badge-block", element="h6", innerHTML="Badge")
		component_badge_block.visibilityCondition = {
			"key": "show_badge",
			"comesFrom": "props",
		}

		component_root.attach_children(component_title_block, component_age_block, component_badge_block)
		component_root.props = {
			"title": {
				"label": "Title",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": None,
				"propOptions": {
					"isRequired": False,
					"type": "string",
					"options": {"defaultValue": "Default Header Title"},
				},
			},
			"age": {
				"label": "Age",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": None,
				"propOptions": {
					"isRequired": False,
					"type": "number",
					"options": {"defaultValue": 25},
				},
			},
			"show_badge": {
				"label": "Show Badge",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": None,
				"propOptions": {
					"isRequired": False,
					"type": "boolean",
					"options": {"defaultValue": False},
				},
			},
		}
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
			}
		).insert()

		body = Block(
			element="div",
			originalElement="body",
		)

		component_root_copy = Block(extendedFromComponent=component.name)
		component_title_block_copy = Block(isChildOfComponent=component.name, referenceBlockId="title-block")
		component_age_block_copy = Block(isChildOfComponent=component.name, referenceBlockId="age-block")
		component_badge_block_copy = Block(isChildOfComponent=component.name, referenceBlockId="badge-block")

		component_root_copy.attach_children(
			component_title_block_copy, component_age_block_copy, component_badge_block_copy
		)
		body.attach_children(component_root_copy)

		page_with_default_values = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Std Props Test",
				"published": 1,
				"route": "/block-std-props-test-no-overrides",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		component_root_copy.props = {
			"title": {
				"label": "Title",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": "Overridden Header Title",
				"propOptions": {
					"isRequired": False,
					"type": "string",
					"options": {"defaultValue": "Default Header Title"},
				},
			},
			"age": {
				"label": "Age",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": 29,
				"propOptions": {
					"isRequired": False,
					"type": "number",
					"options": {"defaultValue": 25},
				},
			},
			"show_badge": {
				"label": "Show Badge",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": True,
				"propOptions": {
					"isRequired": False,
					"type": "boolean",
					"options": {"defaultValue": False},
				},
			},
		}

		page_with_overridden_values = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Std Props Test With Overrides",
				"published": 1,
				"route": "/block-std-props-test-overrides",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content_with_default_values = get_response_content("/block-std-props-test-no-overrides")
			content_with_overridden_values = get_response_content("/block-std-props-test-overrides")

			self.assertEqual(
				"Default Header Title",
				get_html_for(content_with_default_values, "tag", "h1", only_content=True),
			)
			self.assertEqual("25", get_html_for(content_with_default_values, "tag", "h4", only_content=True))
			self.assertFalse("Badge" in get_html_for(content_with_default_values, "tag", "h6"))

			self.assertEqual(
				"Overridden Header Title",
				get_html_for(content_with_overridden_values, "tag", "h1", only_content=True),
			)
			self.assertEqual(
				"29", get_html_for(content_with_overridden_values, "tag", "h4", only_content=True)
			)
			self.assertTrue("Badge" in get_html_for(content_with_overridden_values, "tag", "h6"))
		finally:
			page_with_default_values.delete()
			page_with_overridden_values.delete()
			component.delete()

	def test_repeater_from_std_props(self):
		component_root = Block(
			blockId="navbar-wrapper-block",
			element="header",
			blockName="navbar",
		)
		component_repeater_block = Block(
			blockId="repeater-block",
			element="nav",
			blockName="nav",
			isRepeaterBlock=True,
		)
		component_repeater_block.attach_data_key("links", "innerHTML", type="key", comesFrom="props")
		component_link_block = Block(
			blockId="link-block", element="a", innerHTML="Home", attributes={"href": "/home"}
		)
		component_link_block.set_dynamic_value("key", "key", "innerHTML")
		component_link_block.set_dynamic_value("value", "attribute", "href")

		component_repeater_block.attach_children(component_link_block)
		component_root.attach_children(component_repeater_block)
		component_root.props = {
			"links": {
				"label": "Links",
				"isStandard": True,
				"isDynamic": False,
				"isPassedDown": True,
				"comesFrom": None,
				"value": None,
				"propOptions": {
					"isRequired": False,
					"type": "object",
					"options": {
						"minItems": None,
						"maxItems": None,
						"defaultValue": {
							"1. Home": "/",
							"2. Products": "/products",
							"3. About Us": "/about",
						},
					},
				},
			}
		}

		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"block": component_root.as_json(),
			}
		).insert()

		body = Block(
			element="div",
			originalElement="body",
		)
		component_root_copy = Block(extendedFromComponent=component.name)
		component_repeater_block_copy = Block(
			isChildOfComponent=component.name, referenceBlockId="repeater-block", isRepeaterBlock=True
		)
		component_link_block_copy = Block(isChildOfComponent=component.name, referenceBlockId="link-block")
		component_repeater_block_copy.attach_children(component_link_block_copy)
		component_root_copy.attach_children(component_repeater_block_copy)
		body.attach_children(component_root_copy)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Std Props Repeater Test",
				"published": 1,
				"route": "/block-std-props-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()
		try:
			content = get_response_content("/block-std-props-test")
			self.assertEqual("1. Home", get_html_for(content, "tag", "a", only_content=True))
			self.assertTrue('href="/"' in get_html_for(content, "tag", "a", only_content=False))
			self.assertEqual("2. Products", get_html_for(content, "tag", "a", index=1, only_content=True))
			self.assertTrue(
				'href="/products"' in get_html_for(content, "tag", "a", index=1, only_content=False)
			)
			self.assertEqual("3. About Us", get_html_for(content, "tag", "a", index=2, only_content=True))
			self.assertTrue('href="/about"' in get_html_for(content, "tag", "a", index=2, only_content=False))
		finally:
			page.delete()
			component.delete()

	def test_dark_mode_img(self):
		body = Block(
			element="div",
			originalElement="body",
		)
		image_block = Block(
			element="img",
			attributes={
				"src": "/files/light-mode-image.png",
				"darkSrc": "/files/dark-mode-image.png",
				"alt": "Test Image",
			},
		)
		image_block_only_dark_mode = Block(
			element="img",
			attributes={
				"darkSrc": "/files/another-dark-mode-image.png",
				"alt": "Test Image",
			},
		)
		body.attach_children(image_block, image_block_only_dark_mode)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dark Mode Image Test",
				"published": 1,
				"route": "/dark-mode-image-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dark-mode-image-test")
			self.assertTrue(
				'src="/files/light-mode-image.png"' in get_html_for(content, "tag", "img", only_content=False)
			)
			self.assertTrue(
				'srcset="/files/dark-mode-image.png"'
				in get_html_for(content, "tag", "source", only_content=False)
			)
			self.assertTrue(
				'style="display: none;"' in get_html_for(content, "tag", "source", only_content=False)
			)
			self.assertTrue(
				'src="/files/another-dark-mode-image.png"'
				in get_html_for(content, "tag", "img", index=1, only_content=False)
			)
			self.assertTrue("--builder-image-dim: brightness(0.85) contrast(1.05)" in content)
			self.assertTrue("img { filter: var(--builder-image-dim, none) }" in content)
		finally:
			page.delete()

	def test_dark_mode_img_keeps_absolute_and_data_urls(self):
		body = Block(element="div", originalElement="body")
		absolute = Block(
			element="img",
			attributes={"src": "/files/light.png", "darkSrc": "https://cdn.example.com/dark mode.png?v=2"},
		)
		inline = Block(
			element="img",
			attributes={
				"src": "/files/light.png",
				"darkSrc": "data:image/svg+xml,%3Csvg width='5' fill='#fff'%3E%3C/svg%3E",
			},
		)
		body.attach_children(absolute, inline)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dark Mode Image URL Test",
				"published": 1,
				"route": "/dark-mode-image-url-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dark-mode-image-url-test")
			self.assertIn(
				'srcset="https://cdn.example.com/dark%20mode.png?v=2"',
				get_html_for(content, "tag", "source", only_content=False),
			)
			self.assertIn(
				"srcset=\"data:image/svg+xml,%3Csvg%20width='5'%20fill='%23fff'%3E%3C/svg%3E\"",
				get_html_for(content, "tag", "source", index=1, only_content=False),
			)
		finally:
			page.delete()

	def test_nested_repeater_from_page_data(self):
		body = Block(
			element="div",
			originalElement="body",
		)
		parent_repeater = Block(element="div", isRepeaterBlock=True)
		child_repeater = Block(element="div", isRepeaterBlock=True)
		wrapper_div = Block(element="div")

		parent_repeater.attach_data_key("item_group", "dataKey")
		child_repeater.attach_data_key("group", "dataKey")

		item_name = Block(element="h2")
		item_price = Block(element="span")

		item_name.set_dynamic_value("name", "key", "innerHTML")
		item_price.set_dynamic_value("price", "key", "innerHTML")

		wrapper_div.attach_children(item_name, item_price)
		child_repeater.attach_children(wrapper_div)
		parent_repeater.attach_children(child_repeater)
		body.attach_children(parent_repeater)

		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Nested Repeater Blocks Test",
				"published": 1,
				"route": "/nested-repeater-blocks-test",
				"page_data_script": repeater_page_data_script,
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/nested-repeater-blocks-test")
			self.assertTrue("Item A1" in get_html_for(content, "tag", "h2"))
			self.assertTrue("$10" in get_html_for(content, "tag", "span"))
			self.assertTrue("Item A2" in get_html_for(content, "tag", "h2", index=1))
			self.assertTrue("$20" in get_html_for(content, "tag", "span", index=1))
			self.assertFalse("Item B1" in get_html_for(content, "tag", "h2"))
			self.assertFalse("$15" in get_html_for(content, "tag", "span"))
			self.assertFalse("Item B2" in get_html_for(content, "tag", "h2", index=1))
			self.assertFalse("$25" in get_html_for(content, "tag", "span", index=1))
		finally:
			page.delete()

	def test_set_fonts(self):
		from builder.builder.doctype.builder_page.builder_page import set_fonts

		font_map = {}
		styles = [
			{"fontFamily": "Inter", "fontWeight": "bold"},
			{"fontFamily": "Inter", "fontWeight": 400},
			{"fontFamily": "'Open Sans'", "fontWeight": "600"},
			{"fontFamily": "Impact", "fontWeight": "800"},  # System font, should be skipped
			{"fontFamily": "Inter", "fontWeight": "bold"},  # Duplicate
		]

		set_fonts(styles, font_map)

		self.assertIn("Inter", font_map)
		self.assertIn("Open Sans", font_map)
		self.assertNotIn("Impact", font_map)

		# Weights should be normalized to integers and deduplicated
		self.assertEqual(font_map["Inter"]["weights"], [400, 700])
		self.assertEqual(font_map["Open Sans"]["weights"], [600])

	def test_set_fonts_uses_primary_family_from_fallback_list(self):
		from builder.builder.doctype.builder_page.builder_page import set_fonts

		font_map = {}
		set_fonts([{"fontFamily": "Inter, sans-serif", "fontWeight": "500"}], font_map)

		# Only the first family is requested, not the whole CSS stack
		self.assertIn("Inter", font_map)
		self.assertNotIn("Inter, sans-serif", font_map)

	def test_get_google_font_urls(self):
		from builder.builder.doctype.builder_page.builder_page import get_google_font_urls

		font_map = {
			"Newsreader": {"weights": [500]},
			"Open Sans": {"weights": [700, 400]},
			"Foo & Bar": {"weights": [400]},
		}
		urls = get_google_font_urls(font_map)

		# One combined request per family: 400 always included, weights sorted, family
		# name URL-encoded (spaces -> +, reserved chars escaped so the URL can't break)
		self.assertEqual(
			urls,
			[
				"https://fonts.googleapis.com/css2?family=Newsreader:wght@400;500&display=swap",
				"https://fonts.googleapis.com/css2?family=Open+Sans:wght@400;700&display=swap",
				"https://fonts.googleapis.com/css2?family=Foo+%26+Bar:wght@400&display=swap",
			],
		)

	def test_get_google_font_urls_with_italics(self):
		"""Fonts used in italic get the ital axis in the same single request, at
		every weight the family is used at, since <em>/<i> inherit their weight."""
		from builder.builder.doctype.builder_page.builder_page import get_google_font_urls

		font_map = {
			"Roboto": {"weights": [400, 700], "italics": [400]},
			"Lora": {"weights": [400], "italics": [600]},
			# untouched fonts keep the exact legacy URL shape
			"Open Sans": {"weights": [400]},
		}
		urls = get_google_font_urls(font_map)
		self.assertEqual(
			urls,
			[
				"https://fonts.googleapis.com/css2?family=Roboto:ital,wght@0,400;0,700;1,400;1,700&display=swap",
				"https://fonts.googleapis.com/css2?family=Lora:ital,wght@0,400;1,400;1,600&display=swap",
				"https://fonts.googleapis.com/css2?family=Open+Sans:wght@400&display=swap",
			],
		)

	def test_italics_cascade_like_font_family(self):
		"""Italic usage is resolved on the rendered block tree with CSS cascade
		semantics, not per style dict."""
		from builder.builder.doctype.builder_page.builder_page import get_block_html

		def block(styles, children=None, element="div"):
			return {"element": element, "baseStyles": styles, "children": children or []}

		# child sets fontStyle without a family: italics land on the ancestor font
		_, _, font_map, _ = get_block_html(
			[block({"fontFamily": "Fraunces"}, [block({"fontStyle": "italic", "fontWeight": "600"})])]
		)
		self.assertEqual(font_map["Fraunces"]["italics"], [600])

		# italic parent, child only switches family: font-style inherits, so the
		# child family needs its italic faces too
		_, _, font_map, _ = get_block_html(
			[block({"fontFamily": "Fraunces", "fontStyle": "italic"}, [block({"fontFamily": "Lora"})])]
		)
		self.assertEqual(font_map["Fraunces"]["italics"], [400])
		self.assertEqual(font_map["Lora"]["italics"], [400])

		# a child resetting fontStyle: normal breaks the cascade again
		_, _, font_map, _ = get_block_html(
			[
				block(
					{"fontFamily": "Fraunces", "fontStyle": "italic"},
					[block({"fontFamily": "Lora", "fontStyle": "normal"})],
				)
			]
		)
		self.assertNotIn("italics", font_map["Lora"])

	def test_set_italics_from_html(self):
		"""<i>/<em> and inline font-style inside innerHTML register italic usage
		for the block's resolved font."""
		import bs4 as bs

		from builder.builder.doctype.builder_page.builder_page import set_italics_from_html

		font_map = {"Fraunces": {"weights": [400]}, "Lora": {"weights": [400]}}
		soup = bs.BeautifulSoup(
			"Fire is the <i>only</i> recipe and "
			'<span style="font-family: Lora; font-style: italic">this too</span>',
			"html.parser",
		)
		set_italics_from_html(soup, font_map, ancestor_font="Fraunces")
		self.assertEqual(font_map["Fraunces"].get("italics"), [400])
		self.assertEqual(font_map["Lora"].get("italics"), [400])

		# fonts that never made it into the map (e.g. system fonts) are ignored
		font_map_2 = {}
		set_italics_from_html(bs.BeautifulSoup("<i>hi</i>", "html.parser"), font_map_2, "Arial")
		self.assertEqual(font_map_2, {})

	def test_set_fonts_inherits_font_family_from_ancestor(self):
		"""set_fonts should use inherited_font when a style has fontWeight but no fontFamily."""
		from builder.builder.doctype.builder_page.builder_page import set_fonts

		font_map = {}
		styles = [{"fontWeight": "600"}]

		# Without inherited_font, nothing should be added
		set_fonts(styles, font_map)
		self.assertEqual(font_map, {})

		# With inherited_font, the ancestor font should be registered
		set_fonts(styles, font_map, inherited_font="Newsreader")
		self.assertIn("Newsreader", font_map)
		self.assertIn(600, font_map["Newsreader"]["weights"])

	def test_font_weight_inherited_from_parent_block(self):
		"""Child block with only fontWeight should inherit fontFamily from parent in font_map."""
		from builder.builder.doctype.builder_page.builder_page import get_block_html

		blocks = [
			{
				"element": "div",
				"originalElement": "body",
				"baseStyles": {"fontFamily": "Newsreader"},
				"children": [
					{
						"element": "h1",
						"innerHTML": "Headline",
						"baseStyles": {"fontWeight": "700"},
						"children": [],
					}
				],
			}
		]
		_, _, font_map, _ = get_block_html(blocks)
		self.assertIn("Newsreader", font_map)
		self.assertIn(700, font_map["Newsreader"]["weights"])

	def test_intervar_font_skipped(self):
		"""InterVar should not appear in the font_map — it is loaded via reset.css."""
		from builder.builder.doctype.builder_page.builder_page import get_block_html

		blocks = [
			{
				"element": "div",
				"originalElement": "body",
				"baseStyles": {"fontFamily": "InterVar", "fontWeight": "400"},
				"children": [],
			}
		]
		_, _, font_map, _ = get_block_html(blocks)
		self.assertNotIn("InterVar", font_map)
		self.assertNotIn("intervar", font_map)

	def test_renders_blocks_with_stripped_empty_values(self):
		"""Blocks are saved with empty defaults (attributes={}, classes=[], dataKey=null,
		empty styles, etc.) stripped out to keep documents small"""
		import re

		from builder.builder.doctype.builder_page.builder_page import get_block_html

		def empties():
			return {
				"rawStyles": {},
				"mobileStyles": {},
				"tabletStyles": {},
				"attributes": {},
				"customAttributes": {},
				"classes": [],
				"props": {},
				"dynamicValues": [],
				"dataKey": None,
				"activeState": None,
			}

		full = [
			{
				"blockId": "root",
				"element": "div",
				"originalElement": "body",
				"baseStyles": {"display": "flex"},
				"children": [
					{
						"blockId": "child1",
						"element": "h1",
						"innerHTML": "Hello World!",
						"baseStyles": {"color": "red"},
						"children": [],
						**empties(),
					}
				],
				**empties(),
			}
		]
		stripped = [
			{
				"blockId": "root",
				"element": "div",
				"originalElement": "body",
				"baseStyles": {"display": "flex"},
				"children": [
					{
						"blockId": "child1",
						"element": "h1",
						"innerHTML": "Hello World!",
						"baseStyles": {"color": "red"},
					}
				],
			}
		]

		# CSS class names are a random hash per render (frappe.generate_hash) — ignore them.
		def normalize(text):
			return re.sub(r"[0-9a-f]{8,}", "H", text)

		html_full, css_full, _, _ = get_block_html(full)
		html_stripped, css_stripped, _, _ = get_block_html(stripped)

		self.assertIn("Hello World!", html_stripped)
		self.assertEqual(normalize(html_full), normalize(html_stripped))
		self.assertEqual(normalize(css_full), normalize(css_stripped))

		# A block carrying dynamicValues but with attributes/styles stripped used to
		# raise KeyError in set_dynamic_content_placeholders — guard against regression.
		dynamic = [
			{
				"blockId": "root",
				"element": "div",
				"originalElement": "body",
				"baseStyles": {"display": "flex"},
				"children": [
					{
						"blockId": "img1",
						"element": "img",
						"dynamicValues": [
							{"key": "logo", "type": "attribute", "property": "src", "comesFrom": "dataScript"}
						],
					}
				],
			}
		]
		html_dynamic, _, _, _ = get_block_html(dynamic)
		self.assertIn("logo", html_dynamic)

		with_unset_style = [
			{
				"blockId": "root",
				"element": "div",
				"originalElement": "body",
				"baseStyles": {"color": "red", "display": None},
				"children": [],
			}
		]
		_, css_unset, _, _ = get_block_html(with_unset_style)
		self.assertIn("color: red", css_unset)
		self.assertNotIn("display:", css_unset)
		self.assertNotIn("None", css_unset)

	def test_renders_legacy_raw_styles_from_base_styles(self):
		from builder.builder.doctype.builder_page.builder_page import get_block_html

		blocks = [
			{
				"blockId": "legacy",
				"element": "button",
				"baseStyles": {"background": "red"},
				"rawStyles": {"background": "blue", "hover:background-color": "black"},
				"children": [],
			}
		]

		_, css, _, _ = get_block_html(blocks)

		self.assertIn("background: blue", css)
		self.assertIn(":hover", css)
		self.assertIn("background-color: black", css)
		self.assertNotIn("background: red", css)

	def test_renders_legacy_raw_styles_from_component(self):
		from builder.builder.doctype.builder_page.builder_page import get_block_html

		component_root = {
			"blockId": "comp-root",
			"element": "div",
			"rawStyles": {"text-overflow": "ellipsis"},
			"children": [{"blockId": "comp-child", "element": "span", "rawStyles": {"flex-shrink": "0"}}],
		}
		component = frappe.get_doc(
			{"doctype": "Builder Component", "block": frappe.as_json(component_root)}
		).insert()

		blocks = [
			{
				"blockId": "instance",
				"extendedFromComponent": component.name,
				"children": [{"blockId": "comp-child", "isChildOfComponent": component.name}],
			}
		]

		try:
			_, css, _, _ = get_block_html(blocks)
			self.assertIn("text-overflow: ellipsis", css)
			self.assertIn("flex-shrink: 0", css)
		finally:
			component.delete()

	def test_renders_blocks_with_only_responsive_styles(self):
		from builder.builder.doctype.builder_page.builder_page import get_block_html

		blocks = [{"blockId": "mobile-only", "element": "div", "mobileStyles": {"textOverflow": "ellipsis"}}]

		html, css, _, _ = get_block_html(blocks)

		self.assertIn("fb-", html)
		self.assertIn("@media only screen and (max-width: 576px)", css)
		self.assertIn("text-overflow: ellipsis", css)

	def test_conflicting_routes_picks_last_published(self):
		"""Pages sharing a route should resolve to the most recently published one."""
		from frappe.utils import add_to_date, now_datetime
		from frappe.website.utils import clear_cache as clear_page_cache

		from builder.builder.doctype.builder_page.builder_page import find_page_with_path

		# Frappe strips leading slashes from routes during validation; use without slash
		route = "conflicting-route-test"

		page_older = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Older Published Page",
				"published": 1,
				"route": route,
				"blocks": Block(
					element="div",
					originalElement="body",
					children=[Block(element="h1", innerHTML="Older Published Content")],
				).as_json(wrap_in_array=True),
			}
		).insert()

		page_newer = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Newer Published Page",
				"published": 1,
				"route": route,
				"blocks": Block(
					element="div",
					originalElement="body",
					children=[Block(element="h1", innerHTML="Newer Published Content")],
				).as_json(wrap_in_array=True),
			}
		).insert()

		def clear_caches():
			find_page_with_path.clear_cache()
			clear_page_cache(route)

		try:
			page_older.db_set("published_at", add_to_date(now_datetime(), days=-2))
			page_newer.db_set("published_at", add_to_date(now_datetime(), days=-1))
			clear_caches()

			content = get_response_content(f"/{route}")
			self.assertIn("Newer Published Content", content)

			# Republish the older page — it should now be picked
			page_older.db_set("published_at", now_datetime())
			clear_caches()

			content = get_response_content(f"/{route}")
			self.assertIn("Older Published Content", content)
		finally:
			clear_caches()
			page_older.delete()
			page_newer.delete()

	def test_conflicting_routes_no_published_at_picks_last_created(self):
		"""When published_at is absent, the most recently created page should win."""
		from frappe.utils import add_to_date, now_datetime
		from frappe.website.utils import clear_cache as clear_page_cache

		from builder.builder.doctype.builder_page.builder_page import find_page_with_path

		# Frappe strips leading slashes from routes during validation; use without slash
		route = "conflicting-route-no-published-at-test"

		page_first = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "First Created Page",
				"published": 1,
				"route": route,
				"blocks": Block(
					element="div",
					originalElement="body",
					children=[Block(element="h1", innerHTML="First Created Content")],
				).as_json(wrap_in_array=True),
			}
		).insert()

		page_second = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Second Created Page",
				"published": 1,
				"route": route,
				"blocks": Block(
					element="div",
					originalElement="body",
					children=[Block(element="h1", innerHTML="Second Created Content")],
				).as_json(wrap_in_array=True),
			}
		).insert()

		# Ensure page_first has an older creation timestamp as a tiebreaker
		page_first.db_set("creation", add_to_date(now_datetime(), seconds=-10))

		def clear_caches():
			find_page_with_path.clear_cache()
			clear_page_cache(route)

		try:
			# Both pages have no published_at; creation order should determine the winner
			clear_caches()
			content = get_response_content(f"/{route}")
			self.assertIn("Second Created Content", content)
		finally:
			clear_caches()
			page_first.delete()
			page_second.delete()

	def test_dynamic_number_prop_without_its_root_uses_the_default(self):
		prop = {
			"label": "Count",
			"isStandard": True,
			"isDynamic": False,
			"isPassedDown": False,
			"comesFrom": None,
			"value": None,
			"propOptions": {
				"isRequired": False,
				"type": "number",
				"options": {"defaultValue": 25},
			},
		}
		root = Block(
			element="div",
			blockId="dynamic-number-prop-root",
			clientScript={"js": "void 0;"},
			props={"count": prop},
		)
		component = frappe.get_doc({"doctype": "Builder Component", "block": root.as_json()}).insert()
		instance = Block(
			extendedFromComponent=component.name,
			props={"count": {**prop, "isDynamic": True, "comesFrom": "dataScript", "value": "hero.count"}},
		)
		body = Block(element="div", originalElement="body")
		body.attach_children(instance)
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Dynamic Number Prop Fallback Test",
				"published": 1,
				"route": "/dynamic-number-prop-fallback-test",
				"blocks": body.as_json(wrap_in_array=True),
			}
		).insert()

		try:
			content = get_response_content("/dynamic-number-prop-fallback-test")
			self.assertIn('"count": 25', content)
		finally:
			page.delete()
			component.delete()

	@classmethod
	def tearDownClass(cls):
		cls.page.delete()
		cls.page_with_dynamic_route.delete()


def get_html_for(html, type, value, index=None, only_content=False, list_all=False):
	from bs4 import BeautifulSoup

	soup = BeautifulSoup(html, "html.parser")
	if type == "tag":
		results = soup.find_all(value)
		if list_all:
			return [result.decode_contents() if only_content else str(result) for result in results]
		result = (
			results[index] if index is not None and index < len(results) else results[0] if results else None
		)
		if only_content and result:
			return result.decode_contents()
		return str(result) if result else ""
	if type == "attribute":
		results = soup.find_all(attrs={value: True})
		if list_all:
			return [result.get(value) for result in results if result.get(value)]
		result = (
			results[index] if index is not None and index < len(results) else results[0] if results else None
		)
		return result.get(value) if result and result.get(value) else ""


def get_app_page_data(page):
	return {"page_id": page.name, "title": "from app"}


def insert_published_page(route, heading, **values):
	return frappe.get_doc(
		{
			"doctype": "Builder Page",
			"page_title": heading,
			"route": route,
			"published": 1,
			"blocks": Block(
				element="div",
				originalElement="body",
				children=[Block(element="h1", innerHTML=heading)],
			).as_json(wrap_in_array=True),
			**values,
		}
	).insert()


class TestPagesAHostingAppRefuses(IntegrationTestCase):
	"""frappe.page only compiles its own site's pages, so none may answer a visitor raw
	(builder_can_serve_page). Frappe's DocumentPage is the hosting app's to gate."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.page = insert_published_page("test-refused-page", "Refused Content")
		cls.dynamic_page = insert_published_page(
			"test-refused-dynamic/<name>", "Refused Dynamic Content", dynamic_route=1
		)
		cls.addClassCleanup(cls.dynamic_page.delete)
		cls.addClassCleanup(cls.page.delete)

	def setUp(self):
		# the list is cached in Redis: a refused run must neither read a stale one nor leave one behind
		get_web_pages_with_dynamic_routes.clear_cache()
		self.addCleanup(get_web_pages_with_dynamic_routes.clear_cache)

	def can_render(self, path):
		set_request(method="GET", path=f"/{path}")
		return BuilderPageRenderer(path).can_render()

	def test_a_refused_page_is_not_rendered(self):
		self.assertTrue(self.can_render("test-refused-page"))
		self.assertTrue(self.can_render("test-refused-dynamic/abc"))

		with hosting_hooks(builder_can_serve_page=[refuse]):
			self.assertFalse(self.can_render("test-refused-page"))
			self.assertFalse(self.can_render("test-refused-dynamic/abc"))

	def test_the_hook_hears_the_page_and_the_path(self):
		with patch.object(hooks, "refuse", wraps=hooks.refuse) as hook:
			with hosting_hooks(builder_can_serve_page=[refuse]):
				self.can_render("test-refused-page")

		hook.assert_called_with(self.page.name, "test-refused-page")

	def test_a_hook_without_a_say_serves_every_page(self):
		with hosting_hooks(builder_can_serve_page=[no_say]):
			self.assertTrue(self.can_render("test-refused-page"))
			self.assertTrue(self.can_render("test-refused-dynamic/abc"))

	def test_a_refused_page_leaves_the_path_to_the_editor_and_frappe(self):
		set_request(method="GET", path="/test-refused-page")
		with patch(f"{PAGE_MODULE}.original_resolve_path", return_value="resolved-by-frappe"):
			self.assertEqual(resolve_path("test-refused-page"), "test-refused-page")
			self.assertEqual(resolve_path("test-refused-dynamic/abc"), "test-refused-dynamic/abc")

			with hosting_hooks(builder_can_serve_page=[refuse]):
				self.assertEqual(resolve_path("test-refused-page"), "resolved-by-frappe")
				self.assertEqual(resolve_path("test-refused-dynamic/abc"), "resolved-by-frappe")

	def test_dynamic_routes_leave_out_pages_refused_to_every_request(self):
		"""Frappe's DocumentPage reads this list too, through the get_web_pages_with_dynamic_routes hook"""
		with hosting_hooks(builder_can_serve_page=[refuse_every_request]):
			self.assertNotIn(self.dynamic_page.name, dynamic_page_names())

		get_web_pages_with_dynamic_routes.clear_cache()
		self.assertIn(self.dynamic_page.name, dynamic_page_names())

	def test_saving_a_page_still_clears_the_cached_dynamic_routes(self):
		"""clear_route_cache calls get_web_pages_with_dynamic_routes.clear_cache on every save: the
		function must stay the cached one, not a plain wrapper around it"""
		with hosting_hooks(builder_can_serve_page=[refuse_every_request]):
			dynamic_page_names()

		self.page.clear_route_cache()

		self.assertIn(self.dynamic_page.name, dynamic_page_names())

	def test_a_lookup_that_fails_on_the_schema_answers_no_page(self):
		"""Builder code deployed before its migrate queries columns that are not there yet. The query really
		fails in the database: on Postgres that aborts the transaction, so the rest of the request (the site's
		own www page) must still be able to query"""
		with patch(f"{PAGE_MODULE}.find_page_with_path", side_effect=query_a_missing_column):
			self.assertFalse(self.can_render("test-refused-page"))
		self.assertEqual(frappe.db.sql("select 1")[0][0], 1)

		with patch(f"{PAGE_MODULE}.get_web_pages_with_dynamic_routes", side_effect=query_a_missing_column):
			self.assertFalse(self.can_render("test-refused-dynamic/abc"))
		self.assertEqual(frappe.db.sql("select 1")[0][0], 1)

	def test_resolve_path_survives_a_lookup_that_fails_on_the_schema(self):
		set_request(method="GET", path="/test-refused-page")
		with (
			patch(f"{PAGE_MODULE}.find_page_with_path", side_effect=query_a_missing_column),
			patch(
				f"{PAGE_MODULE}.original_resolve_path",
				side_effect=lambda path: frappe.db.sql("select 1") and path,
			),
		):
			self.assertEqual(resolve_path("test-refused-page"), "test-refused-page")

	def test_a_site_page_still_answers_after_a_lookup_that_fails_on_the_schema(self):
		set_request(method="GET", path="/login")
		answer = get_response("/login").status_code
		with patch(f"{PAGE_MODULE}.find_page_with_path", side_effect=query_a_missing_column):
			response = get_response("/login")

		self.assertEqual(response.status_code, answer)
		self.assertEqual(frappe.db.sql("select 1")[0][0], 1)

	def test_a_refused_404_page_leaves_the_default_not_found_page(self):
		not_found = insert_published_page("404", "Custom Not Found Content")
		self.addCleanup(not_found.delete)
		self.assertIn("Custom Not Found Content", get_response_content("/test-no-such-route"))

		with hosting_hooks(builder_can_serve_page=[refuse]):
			response = get_response("/test-no-such-route")

		self.assertEqual(response.status_code, 404)
		self.assertNotIn("Custom Not Found Content", frappe.safe_decode(response.get_data()))

	def test_the_not_found_page_survives_a_lookup_that_fails_on_the_schema(self):
		# a module named 404 is out of reach of patch()'s dotted path
		not_found_page = importlib.import_module("builder.www.404")

		with patch.object(not_found_page, "find_page_with_path", side_effect=query_a_missing_column):
			response = get_response("/test-no-such-route")

		self.assertEqual(response.status_code, 404)
		self.assertEqual(frappe.db.sql("select 1")[0][0], 1)

	def test_a_site_that_refuses_every_page_lists_none_in_its_sitemap(self):
		self.assertIn("/test-refused-page</loc>", get_response_content("/sitemap.xml"))

		with hosting_hooks(builder_can_serve_page=[refuse_every_request]):
			sitemap = get_response_content("/sitemap.xml")

		self.assertNotIn("/test-refused-page</loc>", sitemap)
		self.assertIn("<urlset", sitemap)


def switch(doctype, is_disabled, get_single_value):
	"""frappe.get_single_value, answering `is_disabled` for `doctype` as given"""

	def answer(single, field, *args, **kwargs):
		if (single, field) == (doctype, "is_disabled"):
			return is_disabled
		return get_single_value(single, field, *args, **kwargs)

	return answer


def query_a_missing_column(*args):
	"""The query a newer Builder runs against a schema that has not been migrated yet"""
	frappe.db.sql("select name from `tabBuilder Page` where `column_a_newer_builder_adds` = 1")


def dynamic_page_names() -> list[str]:
	return [page.name for page in get_web_pages_with_dynamic_routes()]


@contextmanager
def site_without_home_page():
	"""A site with no home page and no live page, as it was afterwards"""
	frappe.db.savepoint("site_without_home_page")
	try:
		frappe.db.set_single_value("Builder Settings", "home_page", "")
		frappe.db.set_single_value("Website Settings", "home_page", "")
		frappe.db.set_value("Builder Page", {"published": 1}, "published", 0)
		yield
	finally:
		frappe.db.rollback(save_point="site_without_home_page")
		frappe.clear_document_cache("Builder Settings", "Builder Settings")
		frappe.cache.delete_key("home_page")
		find_page_with_path.clear_cache()


def home_page_setting() -> str | None:
	return frappe.db.get_single_value("Builder Settings", "home_page")


class TestSiteRoot(IntegrationTestCase):
	def test_the_only_live_page_becomes_the_home_page(self):
		with site_without_home_page():
			page = insert_page("test-first-home", "First Home")
			page.publish()
			self.assertEqual(home_page_setting(), "test-first-home")
			with self.set_user("Guest"):
				self.assertIn("First Home", get_response_content("/"))

	def test_a_second_live_page_leaves_the_home_page_alone(self):
		with site_without_home_page():
			insert_page("test-first-home", "First Home").publish()
			insert_page("test-second-page", "Second Page").publish()
			self.assertEqual(home_page_setting(), "test-first-home")

	def test_a_site_with_other_live_pages_gets_no_home_page(self):
		with site_without_home_page():
			insert_page("test-live-one", "Live One").publish()
			frappe.db.set_single_value("Builder Settings", "home_page", "")
			insert_page("test-live-two", "Live Two").publish()
			self.assertFalse(home_page_setting())

	def test_website_settings_home_page_keeps_the_root(self):
		with site_without_home_page():
			frappe.db.set_single_value("Website Settings", "home_page", "about")
			insert_page("test-first-home", "First Home").publish()
			self.assertFalse(home_page_setting())

	def test_dynamic_and_protected_pages_never_become_the_home_page(self):
		with site_without_home_page():
			insert_page("test-posts/:slug", "Post").publish()
			protected = insert_page("test-members", "Members")
			protected.authenticated_access = 1
			protected.publish()
			self.assertFalse(home_page_setting())

	def test_staging_a_page_does_not_make_it_the_home_page(self):
		with site_without_home_page():
			insert_page("test-staged-home", "Staged").publish_to_staging()
			self.assertFalse(home_page_setting())

	def test_a_home_page_nothing_serves_is_skipped(self):
		with site_without_home_page():
			frappe.db.set_single_value("Builder Settings", "home_page", "test-missing-home")
			self.assertIsNone(get_website_user_home_page())
			draft = insert_page("test-draft-home", "Draft Home")
			frappe.db.set_single_value("Builder Settings", "home_page", draft.route)
			self.assertIsNone(get_website_user_home_page())
			draft.publish_to_staging()
			self.assertEqual(get_website_user_home_page(), "test-draft-home")

	def test_the_root_follows_once_the_home_page_goes_live(self):
		with site_without_home_page():
			insert_page("test-other-live", "Other Live").publish()
			page = insert_page("test-later-home", "Later Home")
			frappe.db.set_single_value("Builder Settings", "home_page", page.route)
			frappe.cache.delete_key("home_page")
			with self.set_user("Guest"):
				self.assertNotEqual(get_home_page(), "test-later-home")
			page.publish()
			with self.set_user("Guest"):
				self.assertEqual(get_home_page(), "test-later-home")

	def test_the_home_page_follows_its_new_route(self):
		with site_without_home_page():
			page = insert_page("test-old-home", "Home")
			page.publish()
			page.route = "test-new-home"
			page.save()
			self.assertEqual(home_page_setting(), "test-new-home")
			self.assertEqual(get_website_user_home_page(), "test-new-home")

	def test_deleting_the_home_page_clears_it(self):
		with site_without_home_page():
			page = insert_page("test-deleted-home", "Home")
			page.publish()
			page.delete()
			self.assertFalse(home_page_setting())
