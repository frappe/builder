from frappe.tests import UnitTestCase

from builder.ai.eval.intent import PageText
from builder.ai.eval.measures import allowance_tokens


class TestIntentChecks(UnitTestCase):
	def test_reads_what_a_visitor_sees_and_where_its_links_go(self):
		markup = (
			"<html><head><title>Bob eval: brief-build</title><style>.price{color:red}</style></head>"
			"<body><h1>Kiln &amp; Clay</h1><script>const price = '₹9,999'</script>"
			"<p>Wheel throwing</p><a href='https://github.com/kiln/clay'>Code</a></body></html>"
		)

		page = PageText.from_html(markup)

		self.assertEqual(
			page.check(("Kiln & Clay", "Wheel throwing", "9,999", "brief-build"))["misses"],
			["9,999", "brief-build"],
		)
		self.assertEqual(page.links, ["https://github.com/kiln/clay"])

	def test_matches_a_fact_however_the_page_writes_it(self):
		page = PageText("Kiln and Clay · Hand-building ₹2800 · Tue–Sun, 10 AM – 8 p.m. · Kids’ Clay Club", [])

		check = page.check(
			(
				"Kiln & Clay",
				"2,800",
				"10am|10:00",
				"8pm|20:00",
				"Kids' clay club",
				"Hand building|Hand-building",
			)
		)

		self.assertEqual(check["misses"], [])

	def test_a_word_ask_matches_only_from_the_start_of_a_word(self):
		page = PageText("Glazes from ₹12,800 a term", [])

		self.assertTrue(page.says("glaze"))
		self.assertFalse(page.says("2,800"))
		self.assertTrue(page.says("12,800"))

	def test_a_link_ask_reads_where_links_go_not_their_text(self):
		page = PageText("Find us on GitHub", ["https://github.com/tracebit/tracebit"])

		check = page.check(("href:github.com", "href:instagram.com", "@tracebit|href:github.com/tracebit"))

		self.assertEqual(check["misses"], ["href:instagram.com"])

	def test_a_run_saved_before_the_page_text_reads_its_block_tree(self):
		root = {
			"element": "div",
			"children": [
				{"element": "h1", "innerHTML": "Kiln &amp; Clay"},
				{"element": "a", "innerHTML": "Book", "attributes": {"href": "https://wa.me/919822011223"}},
			],
		}

		page = PageText.from_blocks(root)

		self.assertTrue(page.says("Kiln & Clay") and page.says("href:wa.me/919822011223"))

	def test_a_scenario_without_asks_reports_nothing(self):
		self.assertIsNone(PageText("anything", []).check(()))


class TestAllowanceTokens(UnitTestCase):
	def test_weighs_cache_reads_and_writes_as_the_allowance_does(self):
		run = {
			"prompt_tokens": 100_000,
			"cached_tokens": 80_000,
			"cache_write_tokens": 10_000,
			"completion_tokens": 2000,
		}

		self.assertEqual(allowance_tokens(run), 10_000 + 8000 + 12_500 + 2000)
		self.assertIsNone(allowance_tokens({"prompt_tokens": 100_000, "completion_tokens": 2000}))
