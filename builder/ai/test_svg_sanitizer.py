import frappe
from frappe.tests import IntegrationTestCase
from lxml import etree

from builder.ai.svg_sanitizer import MAX_SVG_BYTES, SVGSanitizer

SVG = '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 10 10">{}</svg>'


def clean(body: str) -> str:
	return SVGSanitizer.clean(SVG.format(body))


class TestSVGSanitizer(IntegrationTestCase):
	def test_scripts_and_what_holds_html_are_dropped(self):
		out = clean(
			"<script>alert(1)</script><foreignObject><div>hi</div></foreignObject>"
			'<set attributeName="href" to="javascript:alert(1)"/><animate attributeName="fill"/><circle r="4"/>'
		)
		for gone in ("script", "foreignObject", "<div", "<set", "<animate", "alert"):
			self.assertNotIn(gone, out)
		self.assertIn("<circle", out)

	def test_event_handlers_are_dropped(self):
		out = clean(
			'<g onclick="alert(1)" ONMOUSEOVER="alert(2)"><rect width="1" onload="x()" fill="red"/></g>'
		)
		self.assertNotIn("alert", out)
		self.assertNotIn("x()", out)
		self.assertIn('fill="red"', out)

	def test_only_references_inside_the_file_stay(self):
		out = clean(
			'<a xlink:href="javascript:alert(1)"><circle r="2"/></a>'
			'<use xlink:href="https://evil.example/x.svg#a"/><use href="#logo"/>'
			'<image href="https://evil.example/t.png"/><image href="data:image/svg+xml;base64,AAAA"/>'
			'<image href="data:image/png;base64,iVBORw0KGgo="/>'
			'<path d="M0 0" fill="url(https://evil.example/p#g)" stroke="url(#g)"/>'
		)
		self.assertNotIn("evil.example", out)
		self.assertNotIn("javascript", out)
		self.assertNotIn("svg+xml", out)
		self.assertIn('<circle r="2"/>', out)  # a link's drawing stays without the link
		self.assertIn('href="#logo"', out)
		self.assertIn('href="data:image/png;base64,iVBORw0KGgo="', out)
		self.assertIn('stroke="url(#g)"', out)
		self.assertNotIn("fill=", out)

	def test_styles_keep_their_look_but_load_nothing(self):
		out = clean(
			"<style>.a{fill:#f00} .b{background:url(https://evil.example/x.png)} .c > .d{fill:url(#g)}</style>"
			'<style>@import url("https://evil.example/x.css");</style>'
			'<path class="a" d="M0 0" style="fill:url(\'https://evil.example/y\');stroke:#000"/>'
			'<rect style="fill:u\\72l(https://evil.example/z)"/>'
		)
		self.assertNotIn("evil.example", out)
		self.assertNotIn("@import", out)
		self.assertIn(".a{fill:#f00}", out)
		self.assertIn("fill:url(#g)", out)
		self.assertIn('style="fill:none;stroke:#000"', out)

	def test_an_editor_s_own_markup_and_entities_are_left_out(self):
		markup = (
			'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY boom "boom">]>'
			'<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
			'inkscape:version="1.3" viewBox="0 0 1 1"><metadata><rdf/></metadata><text>a &boom; b</text></svg>'
		)
		out = SVGSanitizer.clean(markup)
		self.assertNotIn("inkscape", out)
		self.assertNotIn("metadata", out)
		self.assertNotIn("boom", out)

	def test_the_result_is_a_standalone_svg_document(self):
		out = clean('<defs><linearGradient id="g" gradientTransform="rotate(90)"/></defs><text>a b</text>')
		root = etree.fromstring(out.encode())
		self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
		self.assertIn('gradientTransform="rotate(90)"', out)
		# an SVG without its namespace renders as plain XML when opened at its own address
		bare = SVGSanitizer.clean('<svg viewBox="0 0 1 1"><rect width="1"/></svg>')
		self.assertEqual(etree.fromstring(bare.encode())[0].tag, "{http://www.w3.org/2000/svg}rect")

	def test_what_is_not_an_svg_is_refused(self):
		for markup in ("<html><body/></html>", "not xml", "<svg><g></svg>", " " * (MAX_SVG_BYTES + 1)):
			with self.subTest(markup=markup[:20]), self.assertRaises(frappe.ValidationError):
				SVGSanitizer.clean(markup)
