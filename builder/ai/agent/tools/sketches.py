"""Mockups on choice tiles: an option may carry `sketch`, a minimal HTML page of what
picking it looks like. The server screenshots it and the tile shows the picture, so a
direction is chosen by its look instead of a colour strip."""

import logging
import re
from urllib.parse import quote_plus

import frappe

logger = logging.getLogger(__name__)

# Anything that would run, navigate or embed: a sketch is a still picture.
ACTIVE = (
	re.compile(
		r"<(script|iframe|object|embed|frame|frameset)\b.*?</\1\s*>|<(script|iframe|object|embed|frame|frameset|base)\b[^>]*>",
		re.IGNORECASE | re.DOTALL,
	),
	re.compile(r"<meta\b[^>]*http-equiv[^>]*>", re.IGNORECASE),
	re.compile(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE),
	re.compile(r"javascript:", re.IGNORECASE),
)
# What a sketch may load: this site's files, inline data and Google Fonts. Nothing else
# leaves the server, and nothing waits on a host that never answers.
POLICY = (
	"default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline' https://fonts.googleapis.com; "
	"font-src https://fonts.gstatic.com data:"
)
FONT_FAMILY = re.compile(r"font-family\s*:\s*([^;\"}]+)", re.IGNORECASE)
COLOUR = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
GENERIC_FACES = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "inherit", "initial"}
SYSTEM_FACES = {"georgia", "helvetica", "arial", "times new roman", "times", "courier new", "verdana"}


class Sketch:
	VIEWPORT = (1280, 800)  # one desktop first screen
	PER_CARD = 4
	MAX_CHARS = 20000
	REPLAY_CHARS = 6000  # a minimal mockup fits; a bigger one would crowd the chat's history
	# Opens the markup a card's history keeps, as "label:\nmarkup" entries one blank line apart.
	REPLAY_HEAD = "\n\n[mockup markup, to vary in a later round]\n"

	def __init__(self, markup: str):
		self.markup = markup

	@classmethod
	def take(cls, ui) -> dict[int, "Sketch"]:
		"""Lift each option's `sketch` off the card before it's checked, leaving its `look`
		(fonts, colours) for the cream check and for replay. A screenshot only ever comes
		from a render here, never from the model."""
		taken = {}
		for option in choice_options(ui):
			option.pop("screenshot", None)
			option.pop("look", None)
			markup = option.pop("sketch", None)
			if isinstance(markup, str) and len(markup) <= cls.MAX_CHARS and len(taken) < cls.PER_CARD:
				sketch = taken[id(option)] = cls(markup)
				option["look"] = sketch.look()
		return taken

	@classmethod
	def replay(cls, ui, taken: dict[int, "Sketch"]) -> str:
		"""The sketches as the card's history keeps them, so a later round can vary the
		one they picked and keep everything else."""
		kept = [
			f"{option.get('label') or ''}:\n{taken[id(option)].markup}"
			for option in choice_options(ui)
			if id(option) in taken and len(taken[id(option)].markup) <= cls.REPLAY_CHARS
		]
		return cls.REPLAY_HEAD + "\n\n".join(kept) if kept else ""

	@classmethod
	def without_replay(cls, content: str) -> str:
		"""A card's history without the mockup markup it keeps."""
		return content.partition(cls.REPLAY_HEAD)[0]

	@classmethod
	def replayed(cls, content: str, label: str, labels: list[str]) -> str | None:
		"""The markup a card's history keeps for the option `label`, ending where another of the card's
		options, `labels`, begins its entry."""
		kept = "\n\n" + content.partition(cls.REPLAY_HEAD)[2]
		entry = f"\n\n{label}:\n"
		if not label or entry not in kept:
			return None
		start = kept.index(entry) + len(entry)
		ends = (kept.find(f"\n\n{other}:\n", start) for other in labels if other and other != label)
		return kept[start : min((end for end in ends if end != -1), default=len(kept))]

	@classmethod
	def render_into(cls, ui, taken: dict[int, "Sketch"]) -> None:
		"""Screenshot the sketches of the options still on the card, all in one go."""
		options = [option for option in choice_options(ui) if id(option) in taken]
		for option, url in zip(options, cls.screenshots([taken[id(o)] for o in options]), strict=True):
			if url:
				option["screenshot"] = url

	@classmethod
	def screenshots(cls, sketches: list["Sketch"]) -> list[str | None]:
		if not sketches:
			return []
		try:
			from builder.html_preview_image import render_screens

			width, height = cls.VIEWPORT
			images = render_screens([sketch.document() for sketch in sketches], width=width, height=height)
			return [save_image(image) for image in images]
		except Exception:
			# a tile without its picture still shows its words
			logger.warning("could not render the sketches", exc_info=True)
			return [None] * len(sketches)

	def look(self) -> dict:
		"""What the picture shows, in words the build turn can use."""
		colors = dict.fromkeys(colour.lower() for colour in COLOUR.findall(self.markup))
		return {"fonts": self.fonts()[:4], "colors": list(colors)[:6]}

	def fonts(self) -> list[str]:
		faces = (match.split(",")[0].strip().strip("'\"") for match in FONT_FAMILY.findall(self.markup))
		return list(dict.fromkeys(face for face in faces if face and face.lower() not in GENERIC_FACES))

	def document(self) -> str:
		body = self.still()
		head = f'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{POLICY}">'
		# their faces by name, one link each so an unknown family fails alone
		head += "".join(
			f'<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family={quote_plus(face)}&display=block">'
			for face in self.fonts()
			if face.lower() not in SYSTEM_FACES
		)
		for opening, insert in ((r"<head\b[^>]*>", head), (r"<html\b[^>]*>", f"<head>{head}</head>")):
			if re.search(opening, body, re.IGNORECASE):
				return re.sub(
					f"({opening})", lambda match: match.group(1) + insert, body, count=1, flags=re.IGNORECASE
				)
		return f'<!doctype html><html><head>{head}</head><body style="margin:0">{body}</body></html>'

	def still(self) -> str:
		"""Strip until nothing changes: a tag split around another can't survive a pass."""
		markup, previous = self.markup, None
		while markup != previous:
			previous = markup
			for pattern in ACTIVE:
				markup = pattern.sub("", markup)
		return markup


def choice_options(ui) -> list[dict]:
	elements = [ui] if isinstance(ui, dict) else ui if isinstance(ui, list) else []
	return [
		option
		for el in elements
		if isinstance(el, dict) and el.get("kind") == "choices"
		for option in el.get("options") or []
		if isinstance(option, dict)
	]


def save_image(image: bytes) -> str:
	"""Private, like the chat's other images: the card reads it as the user."""
	file = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"ai-sketch-{frappe.generate_hash(length=10)}.webp",
			"is_private": 1,
			"folder": "Home/Builder Uploads",
			"content": image,
		}
	).insert(ignore_permissions=True)
	return file.file_url
