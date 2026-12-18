import json
from types import SimpleNamespace
from unittest.mock import patch

from frappe.tests import UnitTestCase

from builder.ai.agent.tools.web import (
	IMAGES_LIMIT,
	LINKS_LIMIT,
	MAX_BYTES,
	MAX_LINKS,
	MAX_RESEARCH_PER_TURN,
	MAX_URL_READS_PER_TURN,
	TEXT_LIMIT,
	extract_title,
	html_to_text,
	pick_fields,
	run_read_url,
	run_research,
)


def ctx(**overrides):
	defaults = {
		"web_read_count": 0,
		"research_count": 0,
		"web_sources": [],
		"web_reads": [],
		"loop_model": "openrouter/test-model",
		"model": "openrouter/test-model",
		"api_key": "key",
	}
	return SimpleNamespace(**{**defaults, **overrides})


class TestHtmlToText(UnitTestCase):
	def test_strips_code_and_keeps_copy(self):
		markup = "<html><script>var x=1;</script><style>.a{}</style><h1>Bakery</h1><p>Since 1―982</p></html>"

		out = html_to_text(markup)

		self.assertIn("Bakery", out)
		self.assertNotIn("var x", out)
		self.assertNotIn(".a{}", out)

	def test_block_tags_become_line_breaks(self):
		out = html_to_text("<p>one</p><p>two</p>")

		self.assertEqual(out, "one\ntwo")

	def test_unescapes_entities_and_reads_title(self):
		self.assertEqual(html_to_text("<p>Fish &amp; Chips</p>"), "Fish & Chips")
		self.assertEqual(extract_title("<title>Caf&eacute; Nine</title>"), "Café Nine")


def fetched(body: bytes, content_type: str = "text/html", url: str = "https://example.com/"):
	"""Every fetch answers 200 with `body`, without touching the network."""
	page = SimpleNamespace(
		headers={"content-type": content_type},
		status_code=200,
		url=url,
		encoding="utf-8",
		iter_content=lambda **kwargs: iter([body]),
	)
	session = SimpleNamespace(get=lambda *args, **kwargs: page)
	return patch("builder.ai.agent.tools.web.public_session", return_value=session)


SPEAKERS = {
	"count": 2,
	"results": [
		{"fullname": "Ada", "biography": "x" * 9000, "avatar_url": "https://a.png", "answers": []},
		{"fullname": "Lin", "biography": "y" * 9000, "avatar_url": None, "answers": []},
	],
}


class TestPickFields(UnitTestCase):
	def test_keeps_named_keys_at_any_depth(self):
		picked = pick_fields(SPEAKERS, {"fullname", "avatar_url"})

		self.assertEqual(
			picked,
			{
				"results": [
					{"fullname": "Ada", "avatar_url": "https://a.png"},
					{"fullname": "Lin", "avatar_url": None},
				]
			},
		)

	def test_nothing_matched_is_none(self):
		self.assertIsNone(pick_fields(SPEAKERS, {"title"}))


class TestReadUrl(UnitTestCase):
	def test_refuses_private_addresses(self):
		out = run_read_url(ctx(), {"url": "http://127.0.0.1:8000/admin"})

		self.assertIn("FAILED", out)
		self.assertIn("private or internal", out)

	def test_reads_a_public_page(self):
		with fetched(b"<title>Example</title><p>Hello there</p>"):
			out = run_read_url(ctx(), {"url": "https://example.com"})

		self.assertTrue(out.startswith("Read https://example.com/"))
		self.assertIn("Hello there", out)

	def test_keeps_the_text_it_read_for_the_page_writer(self):
		context = ctx()
		with fetched(b"<title>Example</title><nav><a href='/a'>A</a></nav><p>Hello there</p>"):
			run_read_url(context, {"url": "https://example.com"})

		[read] = context.web_reads
		self.assertTrue(read.startswith("https://example.com/ — 'Example'\n"))
		self.assertIn("Hello there", read)
		self.assertNotIn("Links on the page", read)

	def test_lists_the_data_links_a_page_declares(self):
		markup = (
			b'<link rel="alternate" hreflang="de" href="/de/">'
			b'<link rel="alternate" type="application/json" title="Event API" href="/api/v1/events/x/">'
			b"<p>Speakers</p>"
		)
		with fetched(markup, url="https://events.example.com/x/speakers/"):
			out = run_read_url(ctx(), {"url": "https://events.example.com/x/speakers/"})

		self.assertIn(
			"Data links the page declares:\n- application/json 'Event API': https://events.example.com/api/v1/events/x/",
			out,
		)
		self.assertNotIn("/de/", out)

	def test_lists_where_links_go_and_which_images_show(self):
		markup = (
			b'<nav><a href="/">Home</a> <a href="#top">Top</a> <a href="javascript:void(0)">Menu</a></nav>'
			b'<a href="/posts/first-light"><span>First</span> light</a>'
			b'<a href="/posts/first-light">Read more</a>'
			b'<a href="https://video.example.org/42" aria-label="Talk video"><svg></svg></a>'
			b'<a href="/about"><img src="/lighthouse.jpg" alt="A lighthouse at dusk"></a>'
			b'<img src="data:image/png;base64,xx">'
		)
		with fetched(markup, url="https://example.com/"):
			out = run_read_url(ctx(), {"url": "https://example.com/"})

		self.assertIn(
			"Links on the page:\n- Home: https://example.com/\n- First light: https://example.com/posts/first-light\n"
			"- Talk video: https://video.example.org/42\n- A lighthouse at dusk: https://example.com/about",
			out,
		)
		self.assertIn("Images on the page:\n- A lighthouse at dusk: https://example.com/lighthouse.jpg", out)
		self.assertNotIn("#top", out)
		self.assertNotIn("javascript:", out)
		self.assertNotIn("data:image", out)

	def test_caps_the_link_list(self):
		# short rows, so the count binds before the listing's budget does
		markup = "".join(f'<a href="/{i}">{i}</a>' for i in range(MAX_LINKS + 10)).encode()
		with fetched(markup, url="https://a.co/"):
			out = run_read_url(ctx(), {"url": "https://a.co/"})

		self.assertIn("… and 10 more", out)

	def test_leaves_out_an_overlong_address(self):
		tracked = "https://shop.example.com/item?utm_source=x&ref=" + "a" * 400
		markup = (
			f'<a href="{tracked}">Tracked</a><a href="/shop">Shop</a>'
			f'<img src="https://cdn.example.com/{"b" * 400}.jpg" alt="Long"><img src="/logo.png" alt="Logo">'
		).encode()
		with fetched(markup):
			out = run_read_url(ctx(), {"url": "https://example.com/"})

		self.assertIn("- Shop: https://example.com/shop", out)
		self.assertIn("- Logo: https://example.com/logo.png", out)
		self.assertNotIn("Tracked", out.split("Links on the page:", 1)[1])
		self.assertNotIn("Long", out)

	def test_a_page_of_long_links_and_images_stays_within_its_listings_budget(self):
		# what one fetch may bring: 150 links and 40 images, each address just short of the cut
		href = "https://shop.example.com/item?ref=" + "a" * 250
		links = "".join(f'<a href="{href}{i}">Item {i}</a>' for i in range(150))
		images = "".join(
			f'<img src="https://cdn.example.com/{"b" * 250}{i}.jpg" alt="p{i}">' for i in range(40)
		)
		markup = f"<title>Shop</title><p>Hello</p>{links}{images}".encode()[:MAX_BYTES]
		with fetched(markup):
			out = run_read_url(ctx(), {"url": "https://example.com/"})

		links_part, images_part = out.split("Links on the page:\n", 1)[1].split("\n\nImages on the page:\n")
		self.assertLessEqual(len(links_part.rsplit("\n", 1)[0]), LINKS_LIMIT)
		self.assertLessEqual(len(images_part.rsplit("\n", 1)[0]), IMAGES_LIMIT)
		self.assertRegex(links_part, r"… and \d+ more$")
		self.assertRegex(images_part, r"… and \d+ more$")
		self.assertLess(len(out), TEXT_LIMIT + LINKS_LIMIT + IMAGES_LIMIT + 500)

	def test_refuses_non_http_schemes(self):
		self.assertIn("FAILED", run_read_url(ctx(), {"url": "ftp://example.com/file"}))

	def test_fields_fit_a_long_json_list_in_one_read(self):
		context = ctx()
		url = "https://api.example.com/speakers"
		with fetched(json.dumps(SPEAKERS).encode(), "application/json", url):
			out = run_read_url(context, {"url": url, "fields": "fullname, avatar_url"})

		self.assertIn('{"results":[{"fullname":"Ada","avatar_url":"https://a.png"}', out)
		self.assertNotIn("truncated", out)
		self.assertEqual(context.web_sources, [{"url": url, "fields": ["fullname", "avatar_url"]}])

	def test_truncated_json_points_at_fields(self):
		with fetched(json.dumps(SPEAKERS).encode(), "application/json"):
			out = run_read_url(ctx(), {"url": "https://example.com"})

		self.assertIn("(truncated; pass `fields` to keep only the keys you need)", out)

	def test_rows_point_at_a_repeater(self):
		with fetched(json.dumps(SPEAKERS).encode(), "application/json"):
			out = run_read_url(ctx(), {"url": "https://example.com", "fields": ["fullname"]})

		self.assertIn("read_skill('forms-and-data')", out)

	def test_a_single_record_is_not_rows(self):
		with fetched(json.dumps(SPEAKERS["results"][0]).encode(), "application/json"):
			out = run_read_url(ctx(), {"url": "https://example.com"})

		self.assertNotIn("forms-and-data", out)

	def test_fields_that_match_nothing_say_so(self):
		with fetched(json.dumps(SPEAKERS).encode(), "application/json"):
			out = run_read_url(ctx(), {"url": "https://example.com", "fields": ["title"]})

		self.assertIn("no title key in this JSON", out)

	def test_fields_on_broken_json_return_the_body(self):
		with fetched(b'{"results": [', "application/json"):
			out = run_read_url(ctx(), {"url": "https://example.com", "fields": ["title"]})

		self.assertIn('{"results": [', out)

	def test_rereading_a_source_records_it_once(self):
		context = ctx()
		with fetched(b"<p>Hello</p>"):
			run_read_url(context, {"url": "https://example.com"})
			run_read_url(context, {"url": "https://example.com"})

		self.assertEqual(context.web_sources, [{"url": "https://example.com/"}])

	def test_caps_reads_per_turn(self):
		out = run_read_url(ctx(web_read_count=MAX_URL_READS_PER_TURN), {"url": "https://example.com"})

		self.assertIn("limit reached", out)


class TestResearch(UnitTestCase):
	def test_uses_the_online_variant_of_the_loop_model(self):
		with patch("builder.ai.llm.complete", return_value="- Finding (https://src)") as complete:
			out = run_research(ctx(), {"question": "What are Café Nine's opening hours?"})

		self.assertEqual(out, "- Finding (https://src)")
		self.assertTrue(complete.call_args.args[0].endswith(":online"))

	def test_falls_back_helpfully_off_openrouter(self):
		out = run_research(ctx(loop_model="codex/gpt-x", model="codex/gpt-x"), {"question": "q"})

		self.assertIn("FAILED", out)
		self.assertIn("read_url", out)

	def test_caps_research_per_turn(self):
		out = run_research(ctx(research_count=MAX_RESEARCH_PER_TURN), {"question": "q"})

		self.assertIn("limit reached", out)
