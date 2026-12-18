"""Whether the patches an edit script applied show on the page, checked on the server at no
model cost. The tree taking a patch doesn't mean the page shows it: a component instance renders
its component's attributes, styles and text under its own, so removing one there changes
nothing, and bound text or attributes render their data. Each patched block is rendered the way
the published page renders it, and every field that doesn't show is reported with what the page
shows instead."""

import copy
import logging
import re

import frappe

from builder.ai import markup
from builder.ai.agent.selectors import find_block, walk_blocks

logger = frappe.logger("builder.ai.agent.render_check")
logger.setLevel(logging.INFO)

# Stamped on the copy of the block that is rendered, to find its tag in the output.
MARK = "data-render-check"
STYLE_CLASS = re.compile(r"^fb-[0-9a-z]+$")
# One rule as builder_page.append_style and append_state_style write it, media query optional.
RULE = re.compile(
	r"(?:@media only screen and \(max-width: (\d+)px\) \{ )?\.(fb-[0-9a-z]+)(:[^\s{]+)? \{ (.*?) \}"
)
# The renderer writes these elements as a div.
RENDERED_AS = {"p": "div", "__raw_html__": "div"}
# A dark image renders as a <source> beside the img, and a tracked block's data-track is its id.
UNCHECKED_ATTRS = {"darksrc", "data-track"}
STYLE_ARGS = ("base_styles", "tablet_styles", "mobile_styles")
COMPONENT_NOTE = (
	" (its component sets it, and an instance can't remove what its component sets: give it another "
	"value here, or change the component with edit_component)"
)
BOUND_TEXT = (
	"shows its bound data, not this text, which is only the fallback while the data is empty: unbind "
	"it with bind(text=) or change the data"
)


class RenderCheck:
	def __init__(self, tree):
		self.tree = tree
		# block id -> {field: (line, value)}; a later patch of the same field wins
		self.expected: dict[str, dict] = {}

	def expect(self, line: int, block_id: str, args: dict) -> None:
		"""What an applied update_block patch means the page to show."""
		want = self.expected.setdefault(block_id, {})
		for key, value in (args.get("attributes") or {}).items():
			want[("attr", key)] = (line, value)
		for arg in STYLE_ARGS:
			for key, value in (args.get(arg) or {}).items():
				want[("style", arg, key)] = (line, value)
		text = args["inner_html"] if args.get("inner_html") is not None else args.get("inner_text")
		if text is not None:
			want[("text",)] = (line, str(text))
		if args.get("classes") is not None:
			want[("classes",)] = (line, args["classes"])
		if args.get("element") is not None:
			want[("element",)] = (line, str(args["element"]).strip().lower())
		# text or an attribute bound to data now shows the data, and its value is the fallback on purpose
		bound = bound_now(args)
		for field in [f for f in want if f[0] in ("attr", "text") and f[-1].lower() in bound]:
			del want[field]

	def failures(self) -> list[str]:
		"""'line N: @ref what the page shows instead', for each field that doesn't show."""
		refs = markup.short_refs(self.tree.root) if self.expected else {}
		found = []
		for block_id, want in self.expected.items():
			try:
				shown = RenderedBlock.of(self.tree, block_id)
				misses = shown.misses(want) if shown else []
			except Exception:
				# the check is a safety net: a render it can't do never fails the edit
				logger.warning("render check: could not render %s", block_id, exc_info=True)
				continue
			found += [(line, f"line {line}: @{refs.get(block_id, block_id)} {why}") for line, why in misses]
		return [text for _, text in sorted(found, key=lambda pair: pair[0])]


class RenderedBlock:
	"""A block as the page renders it: its own tag, children left out, and its style rules."""

	def __init__(self, block: dict, tag, css: str, in_component: bool):
		self.block = block
		self.tag = tag
		# a component instance's misses say why once
		self.unexplained = in_component
		self.classes = (tag.get("class") or "").split()
		style_class = next((c for c in self.classes if STYLE_CLASS.match(c)), None)
		# (media max-width or None, state or "") -> declarations; a state gets a rule per property
		self.rules: dict[tuple, str] = {}
		for m in RULE.finditer(css):
			if m.group(2) == style_class:
				key = (m.group(1), m.group(3) or "")
				self.rules[key] = self.rules.get(key, "") + m.group(4)

	@classmethod
	def of(cls, tree, block_id: str) -> "RenderedBlock | None":
		"""Rendered from the outermost component instance around the block, which renders its
		component's blocks under its own."""
		from bs4 import BeautifulSoup

		from builder.builder.doctype.builder_page.builder_page import get_block_html

		chain = lineage(tree.root, block_id)
		if not chain:
			return None
		top = next((b for b in chain if b.get("extendedFromComponent")), chain[-1])
		root = copy.deepcopy(top)
		target = find_block(root, block_id)
		target["children"] = []
		target["customAttributes"] = {**(target.get("customAttributes") or {}), MARK: ""}
		html, style, _, _ = get_block_html(root)
		tag = BeautifulSoup(html, "html.parser", multi_valued_attributes=None).find(attrs={MARK: True})
		if tag is None:
			return None
		del tag.attrs[MARK]
		# get_block_html's <style> tag, whose css it leaves unescaped
		css = style.removeprefix("<style>").removesuffix("</style>")
		return cls(chain[-1], tag, css, in_component=bool(top.get("extendedFromComponent")))

	@property
	def signature(self) -> frozenset:
		return style_signature(self.rules)

	def misses(self, want: dict) -> list[tuple[int, str]]:
		out = []
		for field, (line, value) in want.items():
			check = getattr(self, f"miss_{field[0]}")
			if why := check(value, *field[1:]):
				out.append((line, why))
		return out

	def miss_attr(self, value, key: str) -> str:
		if key.lower() in UNCHECKED_ATTRS:
			return ""
		shown = {k.lower(): v for k, v in self.tag.attrs.items()}.get(key.lower())
		if value is None:
			return f'still renders {key}="{shown}"{self.why_kept()}' if shown is not None else ""
		if shown is None:
			return f"renders without {key}"
		if "{{" in shown and "{{" not in str(value):
			return f"{key} shows its bound data, not {value}: unbind it with bind({key}=) or change the data"
		if key.lower() == "style" and str(value) in shown:
			return ""
		return f'renders {key}="{shown}"' if shown != str(value) else ""

	def miss_text(self, value: str) -> str:
		own = copy.copy(self.tag)
		for code in own.find_all(["script", "style"]):
			code.decompose()
		shown = squash(own.get_text(" "))
		from bs4 import BeautifulSoup

		meant = squash(BeautifulSoup(value, "html.parser").get_text(" "))
		if "{{" in shown and "{{" not in value:
			return BOUND_TEXT
		if meant and meant not in shown:
			return f'shows "{clip(shown)}"'
		if not value.strip() and shown:
			return f'still shows "{clip(shown)}"{self.why_kept()}'
		return ""

	def miss_classes(self, value: list) -> str:
		# a component's own classes stay under an instance's, as they should, so only missing ones count
		missing = [c for c in value if c not in self.classes]
		return f"renders without {' '.join('.' + c for c in missing)}" if missing else ""

	def miss_element(self, value: str) -> str:
		meant = RENDERED_AS.get(value, value)
		return f"renders as <{self.tag.name}>" if self.tag.name != meant else ""

	def miss_style(self, value, arg: str, key: str) -> str:
		from builder.utils import camel_case_to_kebab_case

		width = media_width(arg)
		state, prop = markup.split_state(key)
		css_prop = camel_case_to_kebab_case(prop)
		rule = self.rules.get((width, f":{state}" if state else ""), "")
		shown = re.search(rf"(?:^|;)\s*{re.escape(css_prop)}: ([^;]*)", rule)
		where = {"tablet_styles": " on tablet", "mobile_styles": " on mobile"}.get(arg, "")
		if value is None or value == "":
			return f"still renders {css_prop}: {shown.group(1)}{where}{self.why_kept()}" if shown else ""
		bound = f"{css_prop}: {{{{" in (self.tag.get("style") or "")
		if not width and not state and bound:
			return f"{css_prop} shows its bound data, not {value}"
		stored = (self.block.get(STYLE_KEYS[arg]) or {}).get(key, value)
		if declaration(key, stored) not in f";{rule}":
			return f"renders {css_prop}: {shown.group(1) if shown else '(nothing)'}{where}"
		return ""

	def why_kept(self) -> str:
		note, self.unexplained = (COMPONENT_NOTE if self.unexplained else ""), False
		return note


STYLE_KEYS = {"base_styles": "baseStyles", "tablet_styles": "tabletStyles", "mobile_styles": "mobileStyles"}


def bound_now(args: dict) -> set[str]:
	"""What an update_block patch binds to data, lowercased, with its text as "text" (a None
	value unbinds)."""
	bind = args.get("bind") if isinstance(args.get("bind"), dict) else {}
	names = {str(prop).lower() for prop, key in bind.items() if key is not None}
	return {"text" if name == "innerhtml" else name for name in names}


def media_width(arg: str) -> str | None:
	"""The max-width of the media query a device's styles render under; None for base styles."""
	from builder.builder.doctype.builder_page.builder_page import DESKTOP_BREAKPOINT, MOBILE_BREAKPOINT

	widths = {"tablet_styles": DESKTOP_BREAKPOINT - 1, "mobile_styles": MOBILE_BREAKPOINT}
	return str(widths[arg]) if arg in widths else None


def declaration(key: str, value) -> str:
	"""`;prop: value;` as the renderer writes it."""
	from builder.builder.doctype.builder_page.builder_page import get_style
	from builder.utils import camel_case_to_kebab_case

	state, prop = markup.split_state(key)
	if state:
		return f";{camel_case_to_kebab_case(prop)}: {value};"
	return ";" + get_style({prop: value})


def style_signature(rules: dict) -> frozenset:
	"""A block's style rules, which find it among the page's: style class names differ on every
	render, their rules don't. Its font is left out, as the page drops one its parent already set."""
	return frozenset(
		(width, state, part.strip())
		for (width, state), body in rules.items()
		for part in body.split(";")
		if part.strip() and not part.strip().startswith("font-family")
	)


def lineage(root: dict | None, block_id: str) -> list[dict]:
	"""The blocks from the root down to block_id, or [] when it isn't in the tree."""
	chain: list[dict] = []
	for block, depth in walk_blocks(root or {}):
		del chain[depth:]
		chain.append(block)
		if block.get("blockId") == block_id:
			return chain
	return []


def squash(text: str) -> str:
	return " ".join(text.split())


def clip(text: str, limit: int = 80) -> str:
	return text if len(text) <= limit else text[: limit - 1] + "…"
