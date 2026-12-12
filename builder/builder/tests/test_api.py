import io
import os
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from PIL import Image

from builder.api import (
	convert_to_webp,
	create_import_folder,
	duplicate_page,
	get_copy_script_name,
	import_remote_assets,
	import_remote_fonts,
	import_template_group,
	insert_folder,
	open_editor,
	save_client_script,
)

FONT = "https://cdn.example.com/inter.woff2"


def png_bytes(color="red"):
	buffer = io.BytesIO()
	Image.new("RGB", (4, 4), color).save(buffer, "PNG")
	return buffer.getvalue()


def palette_png_bytes():
	buffer = io.BytesIO()
	Image.new("P", (4, 4)).save(buffer, "PNG")
	return buffer.getvalue()


class Response:
	def __init__(self, content=b"data", content_type="image/png", status=200):
		self.content = content
		self.headers = {"content-type": content_type}
		self.status = status

	def raise_for_status(self):
		if self.status >= 400:
			raise Exception(f"HTTP {self.status}")

	def iter_content(self, chunk_size):
		yield self.content


@contextmanager
def serving(*responses):
	with patch("builder.api.public_session") as session:
		session.return_value.get.side_effect = list(responses)
		yield session.return_value.get


class TestImportRemoteAssets(IntegrationTestCase):
	def setUp(self):
		self.cdn = f"https://cdn.example.com/{frappe.generate_hash(length=8)}"

	def test_converts_an_image_to_webp(self):
		url = f"{self.cdn}/hero.png"
		with serving(Response(png_bytes())):
			imported = import_remote_assets([url])

		self.assertTrue(imported[url].endswith(".webp"))

	def test_keeps_svg_by_content_type(self):
		url = f"{self.cdn}/logo.svg"
		with serving(Response(b"<svg/>", "image/svg+xml")):
			imported = import_remote_assets([url])

		self.assertTrue(imported[url].endswith(".svg"))

	def test_keeps_gif_by_extension(self):
		url = f"{self.cdn}/loader.gif"
		with serving(Response(b"GIF89a", "application/octet-stream")):
			imported = import_remote_assets([url])

		self.assertTrue(imported[url].endswith(".gif"))

	def test_reuses_the_file_when_the_same_url_is_imported_twice(self):
		url = f"{self.cdn}/hero.png"
		with serving(Response(png_bytes())):
			first = import_remote_assets([url])
		with serving(Response(png_bytes("blue"))):
			second = import_remote_assets([url])

		self.assertEqual(first[url], second[url])

	def test_fetches_a_repeated_url_once(self):
		url = f"{self.cdn}/hero.png"
		with serving(Response(png_bytes())) as get:
			import_remote_assets([url, url, url])

		self.assertEqual(get.call_count, 1)

	def test_skips_urls_that_are_not_http(self):
		imported = import_remote_assets(["/files/local.png", "data:image/png;base64,x", 42])

		self.assertEqual(imported, {})

	def test_leaves_out_a_url_that_fails(self):
		gone, kept = f"{self.cdn}/gone.png", f"{self.cdn}/hero.png"
		with serving(Exception("boom"), Response(png_bytes())):
			imported = import_remote_assets([gone, kept])

		self.assertNotIn(gone, imported)
		self.assertIn(kept, imported)

	def test_leaves_out_an_asset_over_the_size_limit(self):
		with serving(Response(png_bytes())), patch("builder.api.MAX_ASSET_BYTES", 10):
			imported = import_remote_assets([f"{self.cdn}/huge.png"])

		self.assertEqual(imported, {})

	def test_stops_at_the_import_limit(self):
		urls = [f"{self.cdn}/{i}.png" for i in range(3)]
		with serving(*[Response(png_bytes()) for _ in urls]), patch("builder.api.MAX_IMPORTED_ASSETS", 2):
			imported = import_remote_assets(urls)

		self.assertEqual(len(imported), 2)

	def test_converts_an_image_that_is_not_rgb(self):
		url = f"{self.cdn}/palette.png"
		with serving(Response(palette_png_bytes())):
			imported = import_remote_assets([url])

		self.assertTrue(imported[url].endswith(".webp"))

	def test_accepts_a_json_string(self):
		url = f"{self.cdn}/hero.png"
		with serving(Response(png_bytes())):
			imported = import_remote_assets(frappe.as_json([url]))

		self.assertIn(url, imported)


class TestImportRemoteFonts(IntegrationTestCase):
	def test_imports_a_font_and_registers_the_family(self):
		with serving(Response(b"font", "font/woff2")):
			imported = import_remote_fonts([{"family": "Inter Import", "url": FONT}])

		self.assertTrue(imported["Inter Import"].endswith(".woff2"))
		self.assertTrue(frappe.db.exists("User Font", {"font_name": "Inter Import"}))

	def test_reuses_a_family_that_already_exists(self):
		with serving(Response(b"font", "font/woff2")):
			first = import_remote_fonts([{"family": "Reused Import", "url": FONT}])
			second = import_remote_fonts([{"family": "Reused Import", "url": FONT}])

		self.assertEqual(first["Reused Import"], second["Reused Import"])

	def test_skips_a_url_that_is_not_a_font(self):
		with serving(Response(png_bytes())):
			imported = import_remote_fonts([{"family": "Not A Font", "url": "https://cdn.example.com/x.png"}])

		self.assertEqual(imported, {})

	def test_skips_entries_missing_a_family_or_url(self):
		imported = import_remote_fonts([{"family": "", "url": FONT}, {"family": "Nameless"}, {}])

		self.assertEqual(imported, {})

	def test_leaves_out_a_font_over_the_size_limit(self):
		with serving(Response(b"font", "font/woff2")), patch("builder.api.MAX_FONT_BYTES", 2):
			imported = import_remote_fonts([{"family": "Too Big Import", "url": FONT}])

		self.assertEqual(imported, {})

	def test_accepts_a_json_string(self):
		fonts = frappe.as_json([{"family": "Json Import", "url": FONT}])
		with serving(Response(b"font", "font/woff2")):
			imported = import_remote_fonts(fonts)

		self.assertIn("Json Import", imported)

	def test_stops_at_the_font_limit(self):
		fonts = [{"family": f"Limit {i}", "url": FONT} for i in range(3)]
		with (
			serving(*[Response(b"font", "font/woff2") for _ in fonts]),
			patch("builder.api.MAX_IMPORTED_FONTS", 2),
		):
			imported = import_remote_fonts(fonts)

		self.assertEqual(len(imported), 2)


class TestConvertToWebp(IntegrationTestCase):
	def setUp(self):
		self.url = f"https://cdn.example.com/{frappe.generate_hash(length=8)}.png"

	def test_pulls_an_external_image_as_webp(self):
		with serving(Response(png_bytes())):
			self.assertTrue(convert_to_webp(image_url=self.url).endswith(".webp"))

	def test_keeps_an_existing_file_with_the_same_name(self):
		other_url = self.url.replace("cdn.example.com", "other.example.com")
		with serving(Response(png_bytes("red")), Response(png_bytes("blue"))):
			first = convert_to_webp(image_url=self.url)
			first_content = frappe.get_doc("File", {"file_url": first}).get_content()
			second = convert_to_webp(image_url=other_url)

		self.assertNotEqual(first, second)
		self.assertEqual(frappe.get_doc("File", {"file_url": first}).get_content(), first_content)

	def test_stops_downloading_at_the_size_limit(self):
		endless = Response()
		endless.iter_content = lambda chunk_size: iter(lambda: b"x" * 1024, None)
		with serving(endless), patch("builder.api.MAX_ASSET_BYTES", 4096):
			self.assertRaises(frappe.ValidationError, convert_to_webp, image_url=self.url)

	def test_converts_only_files_inside_builder_assets(self):
		outside = frappe.get_app_path("builder", "www", "outside.png")
		converted = outside.replace(".png", ".webp")
		with open(outside, "wb") as f:
			f.write(png_bytes())
		self.addCleanup(os.remove, outside)
		self.addCleanup(lambda: os.path.exists(converted) and os.remove(converted))

		url = "/builder_assets/../outside.png"
		self.assertEqual(convert_to_webp(image_url=url), url)
		self.assertFalse(os.path.exists(converted))

	def test_refuses_a_user_who_cannot_edit_pages(self):
		email = "builder-website-user@example.com"
		website_user = {
			"doctype": "User",
			"email": email,
			"first_name": "Website",
			"user_type": "Website User",
		}
		user = (
			frappe.db.get_value("User", {"email": email})
			or frappe.get_doc(website_user).insert(ignore_permissions=True).name
		)

		with serving(Response(png_bytes())) as get, self.set_user(user):
			self.assertRaises(frappe.ValidationError, convert_to_webp, image_url=self.url)

		get.assert_not_called()


class TestDuplicatePage(IntegrationTestCase):
	def test_duplicate_of_a_standard_page_is_a_plain_page(self):
		# developer mode off so the standard page is not exported to disk
		with patch.dict(frappe.conf, {"developer_mode": 0}):
			page = frappe.get_doc(
				{"doctype": "Builder Page", "page_title": "Standard", "is_standard": 1, "app": "builder"}
			).insert()
			duplicate = duplicate_page(page.name)

		self.assertFalse(duplicate.is_standard)
		self.assertFalse(duplicate.app)
		self.assertEqual(duplicate.page_title, "Standard (Copy)")

	def test_copies_of_copies_are_numbered(self):
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Numbered"}).insert()
		first = duplicate_page(page.name)
		second = duplicate_page(first.name)
		third = duplicate_page(page.name)

		self.assertEqual(first.page_title, "Numbered (Copy)")
		self.assertEqual(second.page_title, "Numbered (Copy 2)")
		self.assertEqual(third.page_title, "Numbered (Copy 3)")

	def test_copied_script_names_swap_the_hash(self):
		for name in ("fp sidebar", "fp sidebar-8120f", "fp sidebar-8120f-c8371-91f8e"):
			self.assertRegex(get_copy_script_name(name), r"^fp sidebar-[0-9a-f]{5}$")


class TestSaveClientScript(IntegrationTestCase):
	def test_stale_save_is_refused(self):
		script = frappe.get_doc(
			{"doctype": "Builder Client Script", "script_type": "CSS", "script": "a{}"}
		).insert()
		# inserting writes the script file and commits, so remove it the same way
		self.addCleanup(lambda: (frappe.delete_doc("Builder Client Script", script.name), frappe.db.commit()))
		loaded = str(script.modified)

		saved = save_client_script(script.name, "b{}", loaded)

		with self.assertRaises(frappe.TimestampMismatchError):
			save_client_script(script.name, "c{}", loaded)
		save_client_script(script.name, "d{}", saved)
		self.assertEqual(frappe.db.get_value("Builder Client Script", script.name, "script"), "d{}")


GROUP = {
	"name": "zz-harbour",
	"title": "Zz Harbour",
	"pages": [{"name": "zz_harbour_home"}, {"name": "zz_harbour_rooms"}, {"name": "zz_harbour_guide"}],
}
ROUTES = {
	"zz_harbour_home": "templates/zz-harbour/home",
	"zz_harbour_rooms": "templates/zz-harbour/rooms",
	"zz_harbour_guide": "templates/zz-harbour/guides/arrival",
}


def fake_hub_get(method, page=None):
	return {"page": {"page_title": page, "route": ROUTES[page], "blocks": [{"element": "div"}]}}


@patch("builder.api.hub_get", fake_hub_get)
@patch("builder.api.get_template_groups", lambda: [GROUP])
class TestImportTemplateGroup(IntegrationTestCase):
	# each test counts folders and prefixes from scratch
	def tearDown(self):
		frappe.db.rollback()

	def import_routes(self):
		result = import_template_group("zz-harbour")
		routes = frappe.get_all("Builder Page", {"name": ["in", result["pages"]]}, pluck="route")
		return result["folder"], sorted(routes)

	def test_imports_into_a_new_folder_under_one_route_prefix(self):
		folder, routes = self.import_routes()
		self.assertEqual(folder, "Zz Harbour")
		self.assertEqual(routes, ["zz-harbour/guides/arrival", "zz-harbour/home", "zz-harbour/rooms"])

	def test_a_repeat_import_takes_the_next_folder_and_prefix(self):
		self.import_routes()
		folder, routes = self.import_routes()
		self.assertEqual(folder, "Zz Harbour 2")
		self.assertTrue(all(route.startswith("zz-harbour-2/") for route in routes))

	def test_a_taken_folder_name_is_skipped_and_the_transaction_survives(self):
		frappe.get_doc({"doctype": "Builder Project Folder", "folder_name": "Zz Harbour"}).insert()
		self.assertFalse(insert_folder("Zz Harbour"))
		self.assertEqual(create_import_folder("Zz Harbour", "zz-harbour"), ("Zz Harbour 2", "zz-harbour-2"))

	def test_a_group_with_no_fetchable_pages_creates_no_folder(self):
		with patch("builder.api.hub_get", lambda method, page=None: None):
			self.assertRaises(frappe.ValidationError, import_template_group, "zz-harbour")
		self.assertFalse(frappe.db.exists("Builder Project Folder", "Zz Harbour"))


class TestOpenEditor(UnitTestCase):
	def test_redirects_to_the_site_builder_path(self):
		with patch.dict(frappe.local.conf, builder_path="studio"), patch.dict(frappe.local.response):
			open_editor()
			self.assertEqual(frappe.local.response["type"], "redirect")
			self.assertEqual(frappe.local.response["location"], "/studio")

	def test_redirects_to_a_page_in_the_editor(self):
		with patch.dict(frappe.local.conf, builder_path="studio"), patch.dict(frappe.local.response):
			open_editor(page="new")
			self.assertEqual(frappe.local.response["location"], "/studio/page/new")
