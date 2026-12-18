"""Skills: guides Bob reads only for the work they cover, so the system prompt sent
on every round stays small. One markdown file per skill in this folder; the system
prompt carries just each skill's frontmatter `description` (see Skills.index), and
read_skill, or the loop for a state it can see, puts the body in front of the model."""

import os
import re

from builder.ai.stock_look import LOCAL_FACES, REFLEX_FACES, TIRED_FACES, CompositionDraw, FontDraw

SLOT = re.compile(r"\{\{(\w+)\}\}")
# Text a skill takes at read time: what changes per chat, or what code owns.
SLOTS = {
	"font_draw": lambda seed: FontDraw(seed).sentence(),
	"composition_draw": lambda seed: CompositionDraw(seed).sentence(),
	"stock_faces": lambda seed: ", ".join(REFLEX_FACES + TIRED_FACES),
}


class Skills:
	DIR = os.path.dirname(__file__)

	@classmethod
	def index(cls) -> str:
		lines = [f"- {name}: {cls.parse(name)[0]['description']}" for name in cls.names()]
		return (
			"# Skills\n"
			"Full guides for kinds of work, read with read_skill before that work (one already in "
			"your context this turn needs no read):\n" + "\n".join(lines)
		)

	@classmethod
	def read(cls, name: str, seed: str | None = None, web: bool = True) -> str | None:
		"""A skill's guide, its slots filled; `seed` keeps a chat's draws the same across turns. A run its
		hosting app keeps off the web (`web` False, artifact.may_reach_web) gets no font draw: its faces
		load from Google Fonts, and such a host's pages may load no font from outside (frappe.page's own
		site loads none). It is told to keep the faces the site's pages use instead (LOCAL_FACES), which
		the stock faces after it would otherwise rule out (frappe.page's are InterVar)."""
		if name not in cls.names():
			return None
		slots = SLOTS if web else {**SLOTS, "font_draw": lambda seed: LOCAL_FACES}
		fill = lambda match: slots[match.group(1)](seed) if match.group(1) in slots else match.group(0)  # noqa: E731
		return SLOT.sub(fill, cls.parse(name)[1])

	@classmethod
	def names(cls) -> list[str]:
		return sorted(file[:-3] for file in os.listdir(cls.DIR) if file.endswith(".md"))

	@classmethod
	def parse(cls, name: str) -> tuple[dict, str]:
		if name not in cls.names():
			raise ValueError(f"Unknown skill: {name}")
		# Only exact filenames from this package's skill directory reach the file read.
		with open(os.path.join(cls.DIR, f"{name}.md")) as f:  # nosemgrep: frappe-security-file-traversal
			_, head, body = f.read().split("---\n", 2)
		meta = dict(line.split(": ", 1) for line in head.strip().splitlines())
		return meta, body.strip()
