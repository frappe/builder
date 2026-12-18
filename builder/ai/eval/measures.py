"""What the eval reads off a finished turn: the run, the reply, a card, and the
built page's design fingerprint. No judge model, so two runs compare exactly."""

import json
import re
from itertools import pairwise

from builder.ai.agent.edits import empty_sections
from builder.ai.stock_look import REFLEX_FACES, is_cream

DASHES = "[\u2014\u2013]"
POSITIONED = frozenset({"relative", "absolute", "fixed", "sticky"})
# Bob narrating its own turn to the user: previews, retries, rejected edits
PROCESS = re.compile(r"\b(preview|screenshot|operation|rejected|retr(?:y|ied)|tool calls?|rounds?)\b", re.I)
TEXT_TAGS = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6", "span", "a", "button", "label"})
BOX_TAGS = frozenset({"div", "section", "p", "ul", "ol", "figure", "article", "header", "footer"})
# block fields that land in styles when a model writes them inside the CSS: dead on the page
NOT_CSS = frozenset({"text", "innerHTML", "html", "src", "href", "alt", "class", "classes", "el", "tag"})
CSS_KEY = re.compile(r"^(--[\w-]+|-?[A-Za-z][A-Za-z0-9-]*)$")
# start states that keep a block invisible until something shows it
HIDING = {"opacity": ("0", "0.0"), "visibility": ("hidden",), "display": ("none",)}


class PageMeasure:
	"""The design-gap fingerprint of a built page, read off its block tree: the
	numbers that separated Bob's pages from premium templates (photos, micro-labels,
	type ladder, copy volume) plus the mechanical AI tells."""

	STOCK = re.compile(
		r"\b(elevate|unlock|seamless|effortless|empower|curated|vibrant|nestled|look no further|"
		r"more than just|crafted with care|your journey starts here)\b",
		re.I,
	)

	def __init__(self, root: dict, tokens: dict | None = None):
		self.root = root
		self.blocks = list(walk(root))
		self.tokens = tokens or {}

	def measures(self) -> dict:
		text = " ".join(block_text(b) for b in self.blocks)
		return {
			"sections": len(self.root.get("children") or []),
			"photos": len({src for b in self.blocks if (src := photo_src(b))}),
			"videos": sum(b.get("element") == "video" for b in self.blocks),
			"words": len(text.split()),
			"font_sizes": len({s for b in self.blocks if (s := styles(b).get("fontSize"))}),
			"micro_labels": sum(is_micro_label(b) for b in self.blocks),
			"eyebrow_headings": self.eyebrow_headings(),
			"gradient_text": sum(is_gradient_text(b) for b in self.blocks),
			"dashes": len(re.findall(DASHES, text)),
			"stock_phrases": len(self.STOCK.findall(text)),
			"no_mobile_fallback": sum(lacks_mobile_fallback(b) for b in self.blocks),
			"hidden_start": sum(starts_hidden(b) for b in self.blocks),
			"reflex_faces": sum(is_reflex(face) for face in self.fonts()),
			"cream_ground": int(is_cream(self.ground())),
			"pinned_absolute": self.pinned_absolute(),
			"escaped_text": sum(escapes_text(b) for b in self.blocks),
			"dead_styles": sum(dead_styles(b) for b in self.blocks),
			"overflow_width": sum(overflows_width(b) for b in self.blocks),
			"empty_sections": len(empty_sections(self.root)),
		}

	def pinned_absolute(self) -> int:
		"""Absolute blocks under an unpositioned parent: they pin to the page, not their section."""
		return sum(
			styles(child).get("position") == "absolute" and styles(block).get("position") not in POSITIONED
			for block in self.blocks
			for child in block.get("children") or []
		)

	def look(self) -> dict:
		return {"fonts": sorted(self.fonts()), "ground": self.ground()}

	def fonts(self) -> set[str]:
		return {self.resolve(font) for b in self.blocks if (font := styles(b).get("fontFamily"))}

	def ground(self) -> str:
		return self.resolve(styles(self.root).get("backgroundColor"))

	def resolve(self, value) -> str:
		"""A token handle, var(--<id>), as the value it stands for."""
		handle = re.fullmatch(r"var\(--([\w-]+)\)", str(value or "").strip())
		return str(self.tokens.get(handle.group(1), value) if handle else value or "")

	def eyebrow_headings(self) -> int:
		count = 0
		for block in self.blocks:
			children = block.get("children") or []
			for first, second in pairwise(children):
				count += is_micro_label(first) and second.get("element") in ("h1", "h2", "h3")
		return count


def is_reflex(face: str) -> bool:
	"""One of the faces models reach for by reflex, in any of its cuts."""
	return face.lower().startswith(tuple(reflex.lower() for reflex in REFLEX_FACES))


def escapes_text(block: dict) -> bool:
	"""A text element holding a box child (a div inside a p): the browser closes the p
	early and the child renders without the p's styles."""
	return block.get("element") in TEXT_TAGS and any(
		child.get("element") in BOX_TAGS for child in block.get("children") or []
	)


def overflows_width(block: dict) -> bool:
	"""width:100% plus side padding under content-box sizing: wider than its parent."""
	base = styles(block)
	if str(base.get("width")) not in ("100%", "100vw") or base.get("boxSizing") == "border-box":
		return False
	padding = str(base.get("padding") or "0").split()
	sides = (padding[1::2] if len(padding) > 1 else padding) + [
		str(base.get(k) or "0") for k in ("paddingLeft", "paddingRight")
	]
	return any(side not in ("0", "0px") for side in sides)


def dead_styles(block: dict) -> int:
	keys = [
		k.rpartition(":")[2]
		for key in ("baseStyles", "tabletStyles", "mobileStyles")
		for k in block.get(key) or {}
	]
	return sum(key in NOT_CSS or not CSS_KEY.match(key) for key in keys)


def changed_blocks(before: dict, after: dict) -> int:
	"""Blocks added, removed or altered between two trees: 0 means the edits never landed."""
	fields = ("element", "innerHTML", "baseStyles", "mobileStyles", "tabletStyles", "attributes", "classes")
	sign = {
		b.get("blockId"): json.dumps([b.get(f) for f in fields], sort_keys=True, default=str)
		for b in walk(before)
	}
	sign_after = {
		b.get("blockId"): json.dumps([b.get(f) for f in fields], sort_keys=True, default=str)
		for b in walk(after)
	}
	return sum(sign.get(k) != sign_after.get(k) for k in sign.keys() | sign_after.keys())


def run_measures(runner, seconds: float = 0.0) -> dict:
	usage = runner.usage or {}
	per_call = usage.get("per_call") or []
	return {
		"rounds": len(runner.trace),
		"seconds": round(seconds),
		"prompt_tokens": usage.get("prompt_tokens"),
		"completion_tokens": usage.get("completion_tokens"),
		# the slices of prompt_tokens read from and written to the prompt cache
		"cached_tokens": usage.get("cached_tokens", 0),
		"cache_write_tokens": usage.get("cache_write_tokens", 0),
		# the generation step is the turn's longest single output
		"longest_output": max((call.get("completion") or 0 for call in per_call), default=0),
		"calls": usage.get("calls"),
		"stop_reason": runner.stop_reason,
		"tool_failures": len(runner.tool_context.tool_failures),
	}


def allowance_tokens(usage: dict) -> int | None:
	"""Tokens as frappe.page's allowance counts them (frappe_page/tenant/allowance.py): input and
	output one each, a cache read a tenth, a cache write 1.25. Writes for an hour count 2 there, but
	a turn's tally doesn't split them out, so this runs a little low. None for a run saved before
	the cache split was recorded, whose cached reads would count as full price."""
	if "cached_tokens" not in usage:
		return None
	prompt, cached = usage.get("prompt_tokens") or 0, usage.get("cached_tokens") or 0
	written = usage.get("cache_write_tokens") or 0
	weighted = prompt - cached - written + 0.1 * cached + 1.25 * written
	return round(weighted + (usage.get("completion_tokens") or 0))


def reply_measures(text: str) -> dict:
	return {
		"text": text[:1500],
		"words": len(text.split()),
		"dashes": len(re.findall(DASHES, text)),
		"hype": len(re.findall(r"\b(stunning|beautiful|perfect|elevate|seamless)\b", text, re.I)),
		"exclamations": text.count("!"),
		"emoji": len(re.findall("[\U0001f300-\U0001faff☀-➿]", text)),
		"process_talk": len(PROCESS.findall(text)),
	}


def authored_text(reply: dict) -> str:
	"""What the model wrote: a card's own words, not its rendered text, whose joins
	(an em dash between option label and description) the renderer adds."""
	if reply.get("message_type") != "clarification":
		return reply.get("content") or ""
	card = json.loads(reply.get("metadata_json") or "{}")
	return " ".join(strings(card.get("text"))) + " " + " ".join(strings(card.get("ui")))


def strings(value):
	if isinstance(value, str):
		yield value
	elif isinstance(value, dict | list):
		for item in value.values() if isinstance(value, dict) else value:
			yield from strings(item)


def card_measures(reply: dict) -> dict:
	ui = json.loads(reply.get("metadata_json") or "{}").get("ui") or []
	asks = [el for el in ui if el.get("kind") in ("input", "choices", "color_input", "upload")]
	tiles = [o for el in asks for o in el.get("options") or [] if o.get("colors")]
	return {
		"asks": question_count(ui),
		"kinds": [el.get("kind") for el in asks],
		"options": [o.get("label") for el in asks for o in el.get("options") or []],
		# Bob designs the palette: a colour question, or a tile on the stock cream, is a regression
		"colour_steps": sum(el.get("kind") == "color_input" for el in asks),
		"stock_tiles": sum(any(is_cream(c) for c in o["colors"]) for o in tiles),
	}


def summary_line(result: dict) -> str:
	if "error" in result:
		return f"{result['scenario']}: ERROR {result['error']}"
	run, page = result["run"], result.get("page") or {}
	broke = "".join(f" {why}" for why in result.get("broke") or [])
	verdict = (
		"PASS" if result["ok"] else f"FAIL missing={result['missing']} forbidden={result['forbidden']}{broke}"
	)
	line = f"{result['scenario']}: {verdict} | tools {','.join(result['tools']) or '-'} | rounds {run['rounds']} | {run.get('seconds')}s | prompt {run['prompt_tokens']}"
	if result.get("changed_blocks") is not None:
		line += f" | changed {result['changed_blocks']}"
	if page:
		line += " | " + " ".join(f"{k}={v}" for k, v in page.items())
	reply = result["reply"]
	line += f" | reply {reply['words']}w process={reply.get('process_talk', 0)} pills={len(result.get('suggestions') or [])}"
	return line + f" dashes={reply['dashes']} hype={reply['hype']}"


def walk(block: dict):
	yield block
	for child in block.get("children") or []:
		yield from walk(child)


def styles(block: dict) -> dict:
	return block.get("baseStyles") or {}


def block_text(block: dict) -> str:
	# YAML reads a bare `2019` as a number
	return re.sub(r"<[^>]+>", " ", str(block.get("innerHTML") or ""))


def motion_measures(css: str) -> dict:
	"""How a page's CSS scripts move it: what kind of motion, and whether any of it hides
	content until it plays or ignores a visitor's reduced-motion setting."""
	return {
		"keyframes": len(re.findall(r"@keyframes", css)),
		"scroll_linked": int("animation-timeline" in css),
		"reduced_motion_guard": int("prefers-reduced-motion" in css),
		"hidden_start": len(re.findall(r"opacity\s*:\s*0(?![.\d])", css)),
	}


def photo_src(block: dict) -> str | None:
	src = (block.get("attributes") or {}).get("src") or ""
	return src if block.get("element") == "img" and src and not src.endswith(".svg") else None


def is_micro_label(block: dict) -> bool:
	style = styles(block)
	if style.get("display") == "none":
		return False
	if style.get("textTransform") != "uppercase" or not block_text(block).strip():
		return False
	size = re.match(r"([\d.]+)px", str(style.get("fontSize") or ""))
	return bool(style.get("letterSpacing")) or (size is not None and float(size.group(1)) <= 14)


def is_gradient_text(block: dict) -> bool:
	style = styles(block)
	clip = style.get("backgroundClip") or style.get("WebkitBackgroundClip")
	return clip == "text" and "gradient" in str(style.get("backgroundImage") or "")


def lacks_mobile_fallback(block: dict) -> bool:
	style, mobile = styles(block), block.get("mobileStyles") or {}
	risky = {
		"position": style.get("position") == "sticky"
		or (style.get("position") == "absolute" and not is_region_link(block)),
		"fontSize": str(style.get("fontSize") or "").endswith("vw"),
		"gridTemplateAreas": bool(style.get("gridTemplateAreas")),
	}
	return any(flag and prop not in mobile for prop, flag in risky.items())


def is_region_link(block: dict) -> bool:
	"""A link placed and sized in % over an image: it keeps its region at every width,
	so phones need no fallback. Any other absolute block still does."""
	style = styles(block)
	return block.get("element") == "a" and all(
		str(style.get(prop) or "").endswith("%") for prop in ("left", "top", "width", "height")
	)


def starts_hidden(block: dict) -> bool:
	"""Content invisible from the start that nothing in its styles shows, so it waits on a
	script and stays hidden when the script is slow or fails. A panel its own :target{}
	group opens is hidden on purpose, since a link reaches it, and so is a block a smaller
	screen shows (the hamburger's {display:none} m{display:flex})."""
	base = styles(block)
	return any(
		str(base.get(prop)).strip() in values and not shown_later(block, prop)
		for prop, values in HIDING.items()
	)


def shown_later(block: dict, prop: str) -> bool:
	"""A :target{} group undoes `prop`'s hiding; for display, so does a t{} or m{} value.
	A :hover{} reveal doesn't count: touch screens never show it."""
	reveals = [(device, f"target:{prop}") for device in ("baseStyles", "tabletStyles", "mobileStyles")]
	if prop == "display":
		reveals += [("tabletStyles", prop), ("mobileStyles", prop)]
	return any(
		key in (block.get(device) or {}) and str(block[device][key]).strip() not in HIDING[prop]
		for device, key in reveals
	)


def write_json(path: str, data):
	with open(path, "w") as f:  # nosemgrep
		json.dump(data, f, indent=1, ensure_ascii=False, default=str)


def read_json(path: str):
	with open(path) as f:  # nosemgrep
		return json.load(f)


def question_count(ui: list[dict]) -> int:
	"""Questions as the card steps through them (AIUISpec): an unlabelled input after a
	question, with no text of its own above it, is that question's own-answer box."""
	count, asked = 0, False
	for i, el in enumerate(ui):
		kind = el.get("kind")
		own_answer = kind == "input" and not el.get("label") and asked and ui[i - 1].get("kind") != "text"
		if kind in ("choices", "input", "color_input") and not own_answer:
			count, asked = count + 1, True
	return count
