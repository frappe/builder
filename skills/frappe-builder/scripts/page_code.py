"""Checks for a page's code outside its blocks: head_html, body_html and its CSS client scripts. Each rule is a page
that worked live while the editor showed something else, or code the editor can't show or edit."""

from __future__ import annotations

import re

UPLOADED_CODE = re.compile(
	r"""<(?:script\b[^>]*\bsrc|link\b[^>]*\bhref)\s*=\s*["']?(/files/[^"'\s>]+\.(?:js|css))\b""", re.I
)
IMPORTANT = re.compile(r"!\s*important", re.I)
REDUCED_MOTION = re.compile(r"@media[^{]*prefers-reduced-motion[^{]*\{", re.I)


class PageCode:
	def __init__(self, head_html: str | None, body_html: str | None, styles: dict[str, str]):
		self.html = {"head_html": head_html or "", "body_html": body_html or ""}
		self.styles = styles  # each CSS client script the page links, by name

	def run(self) -> list[tuple[str, str, str]]:
		return [*self.uploaded_code(), *self.overrides()]

	def uploaded_code(self):
		for field, html in self.html.items():
			for url in UPLOADED_CODE.findall(html):
				yield (
					"warn",
					field,
					f"{url} is an uploaded file the editor can't show or edit; make your code a Builder Client"
					" Script linked in client_scripts, and load a library from its CDN",
				)

	def overrides(self):
		for where, css in {**self.html, **{f"client script {n}": c for n, c in self.styles.items()}}.items():
			if count := len(IMPORTANT.findall(outside_reduced_motion(css))):
				yield (
					"warn",
					where,
					f"{count} !important rule(s) beat block styles live, but the editor canvas doesn't load"
					" this CSS, so an edit to those styles in the editor never reaches visitors; put the style"
					" on the block",
				)


def outside_reduced_motion(css: str) -> str:
	"""The CSS without its prefers-reduced-motion blocks, where !important rightly stops every animation."""
	kept, at = [], 0
	for match in REDUCED_MOTION.finditer(css):
		if match.start() < at:
			continue
		kept.append(css[at : match.start()])
		depth, at = 1, match.end()
		while at < len(css) and depth:
			depth += {"{": 1, "}": -1}.get(css[at], 0)
			at += 1
	return "".join(kept) + css[at:]
