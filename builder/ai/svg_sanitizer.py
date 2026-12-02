"""An SVG the user attaches, cleaned so the site can keep and serve it as a file of its own.

Opened at its own address (not through an <img>), an SVG is a document that runs scripts, so the copy a
chat keeps holds drawing only: no script, event handler, foreignObject, link or animation, and nothing
that loads from outside the file. Frappe's sanitize_svg (frappe/utils/html_utils.py) is made for inline
icons: it writes HTML, not XML (an &nbsp; is enough to stop a standalone .svg from rendering), and drops
the <style>, masks, filters and gradient transforms that exported logos draw with. This builds a fresh
XML tree from an allowlist instead, so nothing reaches the output that wasn't copied on purpose.
"""

import re

import frappe
from frappe import _
from lxml import etree

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"
# Vector logos are tens of kilobytes; past this one mostly carries embedded rasters, and its raster
# copy still reaches the model.
MAX_SVG_BYTES = 1024 * 1024

ELEMENTS = frozenset(
	{
		"svg", "g", "defs", "symbol", "use", "switch", "title", "desc", "style",
		"path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "image",
		"text", "tspan", "textPath",
		"linearGradient", "radialGradient", "stop", "pattern", "clipPath", "mask", "marker",
		"filter", "feBlend", "feColorMatrix", "feComponentTransfer", "feComposite", "feConvolveMatrix",
		"feDiffuseLighting", "feDisplacementMap", "feDistantLight", "feDropShadow", "feFlood", "feFuncA",
		"feFuncB", "feFuncG", "feFuncR", "feGaussianBlur", "feMerge", "feMergeNode", "feMorphology",
		"feOffset", "fePointLight", "feSpecularLighting", "feSpotLight", "feTile", "feTurbulence",
	}
)  # fmt: skip
# A link wraps drawing a logo still needs: its children stay, the link goes.
UNWRAPPED = frozenset({"a"})
# An <image> may embed a raster, never another SVG, which would be a document of its own.
EMBEDDED_RASTER = re.compile(r"data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]*", re.IGNORECASE)
ATTRIBUTE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_URL = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE | re.DOTALL)
# What CSS can load or run with. A backslash is refused outright: CSS escapes spell `url(` other ways.
CSS_UNSAFE = re.compile(r"@import|expression\s*\(|javascript:|behavior\s*:|-moz-binding|\\", re.IGNORECASE)


class SVGSanitizer:
	@classmethod
	def clean(cls, markup: str) -> str:
		"""The drawing in `markup`, as a standalone SVG document. Refuses what isn't an SVG."""
		if len(markup.encode()) > MAX_SVG_BYTES:
			frappe.throw(_("Attach an SVG of at most 1 MB."))
		source = cls.parse(markup)
		if not isinstance(source.tag, str) or etree.QName(source).localname != "svg":
			frappe.throw(_("This SVG has no <svg> drawing in it."))
		root = etree.Element(f"{{{SVG_NS}}}svg", nsmap={None: SVG_NS, "xlink": XLINK_NS})
		cls().copy_into(source, root)
		return etree.tostring(root, encoding="unicode")

	@staticmethod
	def parse(markup: str):
		# no DTD, no entities, no network: an SVG's entities can expand without bound, or read local files
		parser = etree.XMLParser(
			resolve_entities=False,
			no_network=True,
			load_dtd=False,
			remove_comments=True,
			remove_pis=True,
			huge_tree=False,
		)
		try:
			return etree.fromstring(markup.encode(), parser)
		except (etree.XMLSyntaxError, ValueError):
			frappe.throw(_("This SVG could not be read."))

	def copy_into(self, source, target) -> None:
		"""Copy `source`'s attributes, text and allowed children onto `target`."""
		self.copy_attributes(source, target)
		target.text = self.text_of(source, source.text)
		self.copy_children(source, target)

	def copy_children(self, source, target) -> None:
		"""Every other element is left out with all it holds: a script, a foreignObject, an animation
		(it can set an href to javascript:), an editor's metadata."""
		for child in source:
			name = self.element_name(child)
			if name in ELEMENTS:
				copied = etree.SubElement(target, f"{{{SVG_NS}}}{name}")
				self.copy_into(child, copied)
				copied.tail = child.tail
			elif name in UNWRAPPED:
				self.copy_children(child, target)

	def copy_attributes(self, source, target) -> None:
		tag = etree.QName(source).localname if isinstance(source.tag, str) else ""
		for key, value in source.attrib.items():
			name = self.attribute_name(key)
			if name and (kept := self.attribute_value(tag, name, value)) is not None:
				target.set(name, kept)

	def text_of(self, source, text: str | None) -> str | None:
		if text and etree.QName(source).localname == "style":
			return self.clean_css(text) or None
		return text

	@staticmethod
	def element_name(element) -> str | None:
		"""An SVG element's local name; None for a comment, an entity or another namespace's element."""
		if not isinstance(element.tag, str):
			return None
		qname = etree.QName(element)
		return qname.localname if qname.namespace in (None, SVG_NS) else None

	@staticmethod
	def attribute_name(key: str) -> str | None:
		"""The name to copy an attribute under, or None to drop it: event handlers, and every namespace
		but xlink's href and xml's space and lang (an editor's own, like inkscape:, mean nothing here)."""
		qname = etree.QName(key)
		if qname.namespace == XLINK_NS and qname.localname == "href":
			return f"{{{XLINK_NS}}}href"
		if qname.namespace == XML_NS and qname.localname in ("space", "lang"):
			return key
		if qname.namespace or not ATTRIBUTE_NAME.fullmatch(key) or key.lower().startswith("on"):
			return None
		return key

	def attribute_value(self, tag: str, name: str, value: str) -> str | None:
		"""`value` as it may stay, or None to drop the attribute: a reference only to something in this
		file, or a raster an <image> embeds."""
		if name in ("href", f"{{{XLINK_NS}}}href"):
			if value.strip().startswith("#") or (tag == "image" and EMBEDDED_RASTER.fullmatch(value.strip())):
				return value
			return None
		if name == "style":
			return self.clean_css(value) or None
		lowered = re.sub(r"\s", "", value).lower()
		if "\\" in value or "javascript:" in lowered or "data:" in lowered:
			return None
		if "url(" in lowered and not self.local_urls_only(value):
			return None
		return value

	def clean_css(self, css: str) -> str:
		"""A stylesheet or style attribute with nothing that loads from outside the file: refused whole
		when it imports, runs or escapes, and an outside url() becomes `none`."""
		css = CSS_COMMENT.sub("", css)
		if CSS_UNSAFE.search(css):
			return ""
		return CSS_URL.sub(
			lambda m: m.group(0) if m.group(2).strip().startswith("#") else "none", css
		).strip()

	@staticmethod
	def local_urls_only(value: str) -> bool:
		return all(target.strip().startswith("#") for _, target in CSS_URL.findall(value))
