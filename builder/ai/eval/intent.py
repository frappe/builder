"""Intent checks: does the built page say what the request asked it to? Read off the page's
rendered text and links, with no model, so they cost nothing and two runs compare exactly.

A scenario declares its asks as strings (Scenario.intent):
- "Meera Iyer": the page's visible text says it. Case, spacing, curly quotes, dash style,
  thousands separators ("2,800" or "2800"), "&" for "and", and "10 AM" for "10am" don't count.
- "8pm|20:00": any one of the alternatives will do.
- "href:github.com": a link on the page points there. It mixes with text alternatives:
  "@tideandtallow|href:instagram.com/tideandtallow".
A word ask matches at the start of a word, so "glaze" finds "glazes" but "2,800" never finds "12,800".
"""

import html
import re
import unicodedata
from html.parser import HTMLParser

from .measures import block_text, walk

LINK = "href:"
# Elements whose text never shows on the page. Not <head> itself: a document missing its
# </head> would hide the whole page.
UNSEEN = frozenset({"script", "style", "noscript", "template", "title"})
TYPOGRAPHY = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "−": "-"})


class PageText:
	"""What a visitor can read on a page and where its links go, as the intent checks match them."""

	def __init__(self, text: str, links: list[str]):
		self.text = text
		self.links = links
		self.folded = fold(text)
		self.folded_links = [fold(link) for link in links]

	@classmethod
	def from_html(cls, markup: str) -> "PageText":
		reader = TextReader()
		reader.feed(markup)
		reader.close()
		# one space between words, not the template's indentation, so the saved text reads
		return cls(" ".join(" ".join(reader.text).split()), reader.links)

	@classmethod
	def from_blocks(cls, root: dict) -> "PageText":
		"""For a run saved before pages were rendered for these checks: the block tree's own
		text, which misses what a data script or a component fills in."""
		blocks = list(walk(root))
		links = [href for b in blocks if (href := (b.get("attributes") or {}).get("href"))]
		return cls(" ".join(block_text(b) for b in blocks), [str(link) for link in links])

	@classmethod
	def from_dict(cls, data: dict) -> "PageText":
		return cls(data.get("text") or "", data.get("links") or [])

	def to_dict(self) -> dict:
		return {"text": self.text, "links": self.links}

	def check(self, asks: tuple) -> dict | None:
		"""The asks the page meets and those it misses; None for a scenario that declares none."""
		if not asks:
			return None
		hits = [ask for ask in asks if self.says(ask)]
		return {"hits": hits, "misses": [ask for ask in asks if ask not in hits]}

	def says(self, ask: str) -> bool:
		return any(self.has(alternative.strip()) for alternative in ask.split("|"))

	def has(self, alternative: str) -> bool:
		if alternative.startswith(LINK):
			target = fold(alternative.removeprefix(LINK))
			return any(target in link for link in self.folded_links)
		needle = fold(alternative)
		# only a word needs a word's start: "$12" may follow "US"
		start = r"(?<!\w)" if needle[:1].isalnum() else ""
		return bool(needle) and re.search(start + re.escape(needle), self.folded) is not None


class TextReader(HTMLParser):
	"""Collects a document's visible text, one piece per text node, and its links' targets."""

	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.text: list[str] = []
		self.links: list[str] = []
		self.unseen = 0

	def handle_starttag(self, tag, attrs):
		if tag in UNSEEN:
			self.unseen += 1
		elif tag == "a" and (href := dict(attrs).get("href")):
			self.links.append(href)

	def handle_endtag(self, tag):
		if tag in UNSEEN and self.unseen:
			self.unseen -= 1

	def handle_data(self, data):
		if not self.unseen:
			self.text.append(data)


def fold(text: str) -> str:
	"""Text as the checks compare it, so a page's own way of writing a fact still matches."""
	text = unicodedata.normalize("NFKC", html.unescape(text)).lower().translate(TYPOGRAPHY)
	text = re.sub(r"(?<=\d),(?=\d)", "", text)
	text = re.sub(r"(?<=\d)\s*([ap])\.?m\b\.?", r"\1m", text)
	text = re.sub(r"\s+&\s+", " and ", text)
	return re.sub(r"\s+", " ", text).strip()
