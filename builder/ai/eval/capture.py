"""The built page as the eval's scores read it, saved beside a run's result: screenshots at desktop
and phone width for the judge (<stem>.webp, <stem>.mobile.webp) and the visible text and links for
the intent checks (<stem>.text.json). Anything that builds a page on a site can save it this way
and be compared, whoever built it (see compare.py)."""

import os

import frappe

from .intent import PageText
from .measures import write_json

# viewport -> file suffix; the desktop one keeps the name runs have always saved it under
SHOTS = {"desktop": ".webp", "mobile": ".mobile.webp"}
TEXT = ".text.json"


class PageCapture:
	def __init__(self, page_id: str, out_dir: str, stem: str):
		self.page_id = page_id
		self.out_dir = out_dir
		self.stem = stem

	def save(self) -> tuple[dict[str, str], PageText | None]:
		"""The screenshots saved, by viewport, and the page's text. A page that won't render
		saves nothing; a viewport the renderer fails on, just no screenshot."""
		try:
			markup = frappe.get_doc("Builder Page", self.page_id).get_preview_html()
		except Exception:
			return {}, None
		text = PageText.from_html(markup)
		write_json(self.path(TEXT), text.to_dict())
		shots = {viewport: path for viewport in SHOTS if (path := self.screenshot(markup, viewport))}
		return shots, text

	def screenshot(self, markup: str, viewport: str) -> str | None:
		from builder.ai.agent.tools.preview import render_markup_image

		try:
			image = render_markup_image(markup, viewport)
		except Exception:
			return None
		path = self.path(SHOTS[viewport])
		with open(path, "wb") as f:  # nosemgrep
			f.write(image)
		return path

	def path(self, suffix: str) -> str:
		return os.path.join(self.out_dir, self.stem + suffix)


def saved_shots(out_dir: str, stem: str) -> dict[str, str]:
	"""The screenshots a run saved for one attempt, by viewport: found by name, so a run folder
	still reads after it is moved."""
	paths = {viewport: os.path.join(out_dir, stem + suffix) for viewport, suffix in SHOTS.items()}
	return {viewport: path for viewport, path in paths.items() if os.path.isfile(path)}
