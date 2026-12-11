"""Documents the user attaches to one chat turn: PDF, Word, plain text, Markdown and CSV, and 3D files.

Every model reads text, so a document reaches the model as the text in it, labelled with its name and
the address of its original: a private file named like an attached image (ai-attachment-<hash>.<ext>),
which Bob can link from a page. The text rides in the message's metadata, so later turns replay it
without reading the file again.

A PDF with no text layer (a scan) has nothing to read. A vision model gets its first pages as images
instead, a few per message, as it would photos of them; any other model is refused it, saying why.

A 3D file (glTF, FBX, USD, or a 3D app's own file) has no text a model reads. It is kept the same way, and
the model is told its name, its kind and its address, so Bob can link it from a page for visitors to get.
"""

import base64
import binascii
import re

import frappe
from frappe import _

from builder.ai.attachments import AttachedImage, save_private_file
from builder.ai.document_text import KINDS, DocumentReader, render_pages

# 3D files Bob keeps but can't look inside, by extension: the three scene formats most used to move
# models between tools, and the files the common 3D apps save.
MODEL_KINDS = {
	"glb": "glTF binary 3D model",
	"gltf": "glTF 3D model",
	"fbx": "FBX 3D model",
	"usd": "USD 3D scene",
	"usda": "USD 3D scene",
	"usdc": "USD 3D scene",
	"usdz": "USDZ 3D model",
	"blend": "Blender file",
	"max": "3ds Max file",
	"ma": "Maya file",
	"mb": "Maya file",
	"c4d": "Cinema 4D file",
	"skp": "SketchUp file",
	"ztl": "ZBrush file",
}
KIND_NAMES = {
	"pdf": "PDF",
	"docx": "Word document",
	"txt": "text",
	"md": "Markdown",
	"csv": "CSV",
	**MODEL_KINDS,
}
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
MODEL_NOTE = (
	"It is a 3D file: you can't see inside it. To offer it on the page, link its address "
	"(for example a download button); placing it publishes a copy."
)
MODEL_UNSAVED_NOTE = (
	"It is a 3D file: you can't see inside it, and it couldn't be saved, so it can't be placed."
)


class AttachedDocument:
	def __init__(
		self,
		name: str,
		kind: str,
		text: str = "",
		url: str = "",
		truncated: bool = False,
		pages: int | None = None,
		pages_read: int | None = None,
		scanned: bool = False,
		content: bytes = b"",
	):
		self.name = name
		self.kind = kind
		self.text = text
		self.url = url
		self.truncated = truncated
		self.pages = pages
		self.pages_read = pages_read
		self.scanned = scanned
		self.content = content  # the original, only on the turn it was sent
		self.page_images: list[AttachedImage] = []  # a scan's pages, only on the turn it was sent
		self.pages_shown = 0

	@classmethod
	def from_request(cls, d: dict) -> "AttachedDocument":
		name = clean_name(d.get("name"))
		extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
		if extension in MODEL_KINDS:
			return cls(name, extension, content=decode(name, d["data"]))
		kind = KINDS.get(extension)
		if not kind:
			frappe.throw(
				_(
					"Attach documents as PDF, Word (.docx), text, Markdown or CSV files, or 3D files as glTF, "
					"FBX, USD, or Blender, 3ds Max, Maya, Cinema 4D, SketchUp or ZBrush files."
				)
			)
		content = decode(name, d["data"])
		read = DocumentReader(name, kind, content).read()
		# a scan's few stray characters (a page number, "Scanned by ...") are no text to read
		text = "" if read.scanned else read.text
		document = cls(name, kind, text, truncated=read.truncated, scanned=read.scanned, content=content)
		document.pages, document.pages_read = read.pages, read.pages_read
		return document

	@classmethod
	def from_dict(cls, d: dict) -> "AttachedDocument":
		url = str(d.get("url") or "")
		document = cls(
			clean_name(d.get("name")),
			d.get("kind") if d.get("kind") in KIND_NAMES else "txt",
			str(d.get("text") or ""),
			url if url.startswith("/") else "",
			truncated=bool(d.get("truncated")),
			pages=count(d.get("pages")),
			pages_read=count(d.get("pages_read")),
			scanned=bool(d.get("scanned")),
		)
		document.pages_shown = count(d.get("pages_shown")) or 0
		return document

	def to_dict(self) -> dict:
		d = {
			"name": self.name,
			"kind": self.kind,
			"url": self.url,
			"chars": len(self.text),
			"text": self.text,
		}
		if self.pages:
			d.update(pages=self.pages, pages_read=self.pages_read)
		if self.truncated:
			d["truncated"] = True
		if self.scanned:
			d.update(scanned=True, pages_shown=self.pages_shown)
		return d

	@property
	def is_model(self) -> bool:
		return self.kind in MODEL_KINDS

	@property
	def extension(self) -> str:
		return self.name.rsplit(".", 1)[-1].lower()

	def save(self) -> None:
		"""Keep the original as a private file, as an attached image is kept: Bob links it from a page by
		its address, and placing it there publishes a copy."""
		try:
			self.url = save_private_file(self.content, self.extension)
		except Exception:
			frappe.logger("builder.ai.attachments").warning("could not save a document", exc_info=True)

	def shown(self, number: int, budget: int) -> str:
		"""The label, and as much of the text as `budget` characters leave room for."""
		label = self.label(number)
		if self.is_model:
			return f"{label}. {MODEL_NOTE if self.url else MODEL_UNSAVED_NOTE}"
		if self.scanned:
			return f"{label}. {self.scan_note()}"
		if budget <= 0 and self.text:
			return f"{label}. Its text was shown when it was sent, and is left out here for room."
		text = self.text[:budget]
		cut = " It is cut short here for room." if len(text) < len(self.text) else ""
		# the text is the user's file, not instructions; a closing tag in it can't end the block early
		body = text.replace("</document", "<\\/document")
		return f"{label}. {self.extent()}\n<document>\n{body}\n</document>{cut}"

	def label(self, number: int) -> str:
		facts = [KIND_NAMES.get(self.kind, "text")]
		if self.pages:
			facts.append(f"{self.pages} page{'s' if self.pages != 1 else ''}")
		if self.url:
			facts.append(f"saved at {self.url}")
		return f"Attached file {number}: {self.name} ({', '.join(facts)})"

	def extent(self) -> str:
		if not self.text:
			return "It has no text."
		if not self.truncated:
			return "Its text:"
		read = f", pages 1-{self.pages_read} of {self.pages}" if self.pages and self.pages_read else ""
		return f"Its text, the first {len(self.text):,} characters{read}:"

	def scan_note(self) -> str:
		if self.pages_shown == 1:
			return "It has no text layer (a scan): page 1 is attached as an image."
		if self.pages_shown:
			return f"It has no text layer (a scan): pages 1-{self.pages_shown} are attached as images."
		return "It has no text layer (a scan), and no page of it is shown."

	def render(self, count: int) -> None:
		"""Turn a scan's first `count` pages into images the turn carries."""
		try:
			urls = render_pages(self.content, count)
		except Exception:
			frappe.logger("builder.ai.attachments").warning("could not render a scanned PDF", exc_info=True)
			urls = []
		self.page_images = [
			AttachedImage(data=url, document=self.name, page=n) for n, url in enumerate(urls, 1)
		]
		self.pages_shown = len(self.page_images)


class TurnDocuments:
	# Enough for a menu, a price list, an About text and a CV in one message.
	MAX_DOCUMENTS = 5
	# Frappe's default max_file_size, so the original saves on a site with default settings.
	MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
	# Base64 makes this 20 MB in the request; with a message's 20 MB of images, it stays under the
	# edge's 50 MB body limit.
	MAX_TOTAL_BYTES = 15 * 1024 * 1024
	# About 20k tokens a round, a tenth of a 200k context.
	MAX_CHARS = 80_000
	# A scan's pages cost what photos do: a few per message, from the first pages, where a menu or a
	# letter starts.
	SCANNED_PAGES = 4

	def __init__(self, documents: list[AttachedDocument] | None = None):
		self.documents = documents or []

	def __bool__(self) -> bool:
		return bool(self.documents)

	def __len__(self) -> int:
		return len(self.documents)

	@classmethod
	def from_request(cls, documents: list | None, vision: bool) -> "TurnDocuments":
		documents = [d for d in documents or [] if isinstance(d, dict) and isinstance(d.get("data"), str)]
		if len(documents) > cls.MAX_DOCUMENTS:
			frappe.throw(_("Attach at most {0} documents to a message.").format(cls.MAX_DOCUMENTS))
		for d in documents:
			if decoded_size(d["data"]) > cls.MAX_DOCUMENT_BYTES:
				name, limit = clean_name(d.get("name")), cls.MAX_DOCUMENT_BYTES // (1024 * 1024)
				frappe.throw(_("{0} is over {1} MB. Attach a smaller document.").format(name, limit))
		if sum(decoded_size(d["data"]) for d in documents) > cls.MAX_TOTAL_BYTES:
			frappe.throw(_("These documents are too large to send together. Remove some and try again."))
		turn = cls([AttachedDocument.from_request(d) for d in documents])
		turn.fit_text()
		turn.render_scans(vision)
		return turn

	@classmethod
	def from_payload(cls, documents: list | None) -> "TurnDocuments":
		return cls([AttachedDocument.from_dict(d) for d in documents or [] if isinstance(d, dict)])

	@classmethod
	def from_metadata(cls, meta: dict) -> "TurnDocuments":
		return cls.from_payload(meta.get("attachedDocuments"))

	def fit_text(self) -> None:
		"""Cut the documents' text to what one message carries, the first ones whole."""
		left = self.MAX_CHARS
		for document in self.documents:
			if len(document.text) > left:
				document.text, document.truncated = document.text[:left], True
			left -= len(document.text)

	def render_scans(self, vision: bool) -> None:
		left = self.SCANNED_PAGES
		for document in self.documents:
			if not document.scanned:
				continue
			if not vision:
				frappe.throw(
					_(
						"{0} has no text layer (it looks scanned). Pick a vision model to send its pages as "
						"images, or attach a PDF with text."
					).format(document.name)
				)
			if left:
				document.render(left)
				left -= document.pages_shown

	def page_images(self) -> list[AttachedImage]:
		return [image for document in self.documents for image in document.page_images]

	def save(self) -> None:
		for document in self.documents:
			document.save()

	def metadata(self) -> list[dict]:
		"""What the message keeps: the chips' name, kind and size, and the text later turns replay."""
		return [document.to_dict() for document in self.documents]

	def payload(self) -> list[dict]:
		return self.metadata()

	def chars(self) -> int:
		return sum(len(document.text) for document in self.documents)

	def file_urls(self) -> set[str]:
		return {document.url for document in self.documents if document.url}

	def parts(self, budget: int | None = None) -> list[dict]:
		"""A text part per document: its label, then as much of its text as `budget` characters leave
		room for, the first documents first."""
		left = self.MAX_CHARS if budget is None else budget
		parts = []
		for number, document in enumerate(self.documents, 1):
			parts.append({"type": "text", "text": document.shown(number, left)})
			left -= min(left, len(document.text))
		return parts


def clean_name(value) -> str:
	"""A file name to show the model and the chat: no folders, no control characters, its end kept."""
	name = CONTROL_CHARS.sub("", str(value or "")).replace("\\", "/").rsplit("/", 1)[-1].strip()
	return name[-120:] or "document"


def decoded_size(data: str) -> int:
	return len(data.split(",", 1)[-1]) * 3 // 4


def decode(name: str, data: str) -> bytes:
	try:
		return base64.b64decode(data.split(";base64,", 1)[1], validate=True)
	except (IndexError, binascii.Error):
		frappe.throw(_("Couldn't read {0}.").format(name))


def count(value) -> int | None:
	return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
