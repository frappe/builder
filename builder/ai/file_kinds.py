"""The kinds of file, other than images and video, that Bob takes in its chat, and what it does with each.

`file_kinds.json` lists them for the server and the editor alike: by kind, its extensions with what a file
of each is, and the media types browsers give them. Every one of them is kept as a private chat attachment,
and the model is told its name, what it is and its address, so Bob can link it from a page (placing it
publishes a copy). A kind's class here adds what more Bob can do with it: read a document's text, set text
in a font. What it learns about a file it keeps in the file's `facts`, which the message stores and later
turns read back. A kind Bob only keeps and links, as it does a 3D file, needs its entry in the JSON and
nothing here.
"""

import json
import logging
import re
from pathlib import Path

import frappe
from frappe import _

from builder.ai.document_text import DocumentReader
from builder.ai.public_files import publish

logger = frappe.logger("builder.ai.attachments")
logger.setLevel(logging.INFO)

SPECS = json.loads(Path(__file__).with_name("file_kinds.json").read_text())


class FileKind:
	"""A kind of file Bob keeps and can link from a page, but can't look inside, such as a 3D file."""

	reads_text = False

	def __init__(self, key: str, spec: dict):
		self.key = key
		self.what = spec["what"]
		self.names = spec["extensions"]

	def read(self, file, sent: dict) -> None:
		"""Learn what the model is told about `file`, before it is saved, from its content and the `sent`
		facts the editor read from it."""

	def saved(self, file) -> None:
		"""Put `file` to use once it is saved."""

	def clean(self, facts: dict) -> dict:
		"""The facts of a file of this kind as a stored message gives them back, cleaned."""
		return {}

	def note(self, file) -> str:
		"""What the model is told it can do with `file`."""
		if not file.url:
			return "You can't see inside it, and it couldn't be saved, so it can't be placed."
		return (
			"You can't see inside it. To offer it on the page, link its address (for example a download "
			"button); placing it publishes a copy."
		)


class TextDocument(FileKind):
	"""A document the model reads: its text rides in the message (documents.py)."""

	reads_text = True

	def read(self, file, sent: dict) -> None:
		read = DocumentReader(file.name, file.kind, file.content).read()
		# a scan's few stray characters (a page number, "Scanned by ...") are no text to read
		file.text = "" if read.scanned else read.text
		file.truncated, file.scanned = read.truncated, read.scanned
		file.pages, file.pages_read = read.pages, read.pages_read


class Font(FileKind):
	"""A font Bob can set text in. It is installed on the site as a User Font, as one the editor uploads
	is, under the name the editor read from inside it. A User Font of that name already on the site is
	the one used. Its facts: `family`, and `font_file`, the public file the site's font is, when there is
	one."""

	# What a font file starts with: TrueType (and Apple's tags for it), OpenType with CFF outlines, WOFF
	# and WOFF2.
	SIGNATURES = (b"\x00\x01\x00\x00", b"true", b"typ1", b"OTTO", b"wOFF", b"wOF2")

	def read(self, file, sent: dict) -> None:
		if not file.content.startswith(self.SIGNATURES):
			frappe.throw(_("{0} isn't a font file.").format(file.name))
		family = font_family(sent.get("family")) or font_family(file.name.rsplit(".", 1)[0])
		file.facts = {"family": family}

	def saved(self, file) -> None:
		if family := file.facts.get("family"):
			file.facts["font_file"] = install_font(family, file.url)

	def clean(self, facts: dict) -> dict:
		font_file = str(facts.get("font_file") or "")
		return {
			"family": font_family(facts.get("family")),
			# a path on this site, never another host's (//host/...)
			"font_file": font_file if font_file.startswith("/") and font_file[1:2] != "/" else "",
		}

	def note(self, file) -> str:
		family = file.facts.get("family")
		if not (family and file.facts.get("font_file")):
			return "It couldn't be installed on this site, so text on the page can't be set in it."
		return (
			f'It is installed on this site as the font "{family}": set font-family to {family} '
			"(or a Font token to it) to use it."
		)


HANDLERS = {"document": TextDocument, "font": Font}
FILE_KINDS = {key: HANDLERS.get(key, FileKind)(key, spec) for key, spec in SPECS.items()}
BY_EXTENSION = {extension: kind for kind in FILE_KINDS.values() for extension in kind.names}


def file_kind(extension: str) -> FileKind | None:
	return BY_EXTENSION.get(extension)


def attachable() -> str:
	"""What a message can carry besides images and video: "documents, 3D files or fonts"."""
	whats = [kind.what for kind in FILE_KINDS.values()]
	return ", ".join(whats[:-1]) + f" or {whats[-1]}" if len(whats) > 1 else whats[0]


def font_family(value) -> str:
	"""A family name the page's CSS takes as written (`font-family: "<name>"` in its @font-face):
	letters, digits, spaces, dots, hyphens and underscores."""
	return " ".join(re.sub(r"[^\w .-]+", " ", str(value or "")).split())[:64]


def install_font(family: str, private_url: str) -> str:
	"""The address of the site's font named `family`, installing the attachment at `private_url` as it
	when there is none. Empty when the user may not install fonts, or it can't be installed."""
	if existing := frappe.db.get_value("User Font", {"font_name": family}, "font_file"):
		return existing
	if not private_url or not frappe.has_permission("User Font", "create"):
		return ""
	# visitors are guests: the page's @font-face needs a public file
	public_url = publish(private_url)
	if not public_url:
		return ""
	frappe.db.savepoint("install_font")
	try:
		frappe.get_doc({"doctype": "User Font", "font_name": family, "font_file": public_url}).insert()
	except Exception:
		frappe.db.rollback(save_point="install_font")
		logger.warning(f"could not install the font {family}", exc_info=True)
		return ""
	return public_url
