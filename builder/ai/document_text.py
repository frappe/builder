"""The text in a document the user attaches, read within bounds a crafted file can't push past.

A PDF is read with pypdf (pure Python: a hostile file costs time, never memory safety) a page at a
time, until the characters, the pages or the time run out; pypdf itself caps what one stream may
inflate to. A Word file is a zip whose every part python-docx reads into memory, so the sizes it
declares are checked first (zipfile stops at a declared size, so they can't lie). Text must be UTF-8.
"""

import base64
import io
import re
import threading
import time
import zipfile
from dataclasses import dataclass

import frappe
from frappe import _

# The extensions Bob reads, and the kind each is read as.
KINDS = {"pdf": "pdf", "docx": "docx", "txt": "txt", "md": "md", "markdown": "md", "csv": "csv"}
# About 10k tokens: a menu, a CV or a brochure whole; a book's first chapters.
MAX_CHARS = 40_000
MAX_PDF_PAGES = 50
PDF_SECONDS = 5
# XML packs about ten to one; a zip bomb packs thousands to one.
MAX_DOCX_ENTRIES = 2000
MAX_DOCX_UNPACKED = 64 * 1024 * 1024
# Letters and digits a page with a text layer has at the least, on average; a scan has a stray few.
SCANNED_CHARS_PER_PAGE = 25
# A scanned page as the editor sends a photo: 1568 px on its long edge, what Claude reads unscaled.
PAGE_EDGE = 1568
# PDFium is not thread-safe, and a web worker serves requests on several threads.
PDFIUM_LOCK = threading.Lock()
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
BLANK_RUNS = re.compile(r"\n{3,}")


@dataclass
class DocumentText:
	text: str
	truncated: bool = False
	pages: int | None = None  # a PDF's page count
	pages_read: int | None = None
	scanned: bool = False  # a PDF with no text layer


class DocumentReader:
	def __init__(self, name: str, kind: str, content: bytes):
		self.name = name
		self.kind = kind
		self.content = content

	def read(self) -> DocumentText:
		"""The document's text, at most MAX_CHARS of it. Refuses, saying why, what isn't the kind its
		name says, or can't be read."""
		if self.kind == "pdf":
			return self.read_pdf()
		if self.kind == "docx":
			return self.read_docx()
		return self.read_text()

	def read_pdf(self) -> DocumentText:
		if b"%PDF-" not in self.content[:1024]:
			self.refuse(_("{0} isn't a PDF."))
		reader = self.open_pdf()
		pages = len(reader.pages)
		texts, size, deadline = [], 0, time.monotonic() + PDF_SECONDS
		for page in reader.pages[:MAX_PDF_PAGES]:
			if size >= MAX_CHARS or time.monotonic() > deadline:
				break
			texts.append(page_text(page))
			size += len(texts[-1])
		letters = sum(ch.isalnum() for text in texts for ch in text)
		# page marks let the model, and the user through it, say where something is
		marked = (f"[Page {n}]\n{text}" for n, text in enumerate(texts, 1)) if pages > 1 else texts
		text = tidy("\n\n".join(marked))
		return DocumentText(
			text[:MAX_CHARS],
			truncated=len(text) > MAX_CHARS or len(texts) < pages,
			pages=pages,
			pages_read=len(texts),
			scanned=letters < SCANNED_CHARS_PER_PAGE * max(len(texts), 1),
		)

	def open_pdf(self):
		from frappe.utils.pdf import pdf_contains_js
		from pypdf import PdfReader

		try:
			reader = PdfReader(io.BytesIO(self.content))
			if reader.is_encrypted and not reader.decrypt(""):
				self.refuse(_("{0} is password-protected. Attach a copy without a password."))
			if not reader.pages:
				self.refuse(_("{0} has no pages."))
			scripted = pdf_contains_js(self.content)
		except frappe.ValidationError:
			raise
		except Exception:
			self.refuse(_("Couldn't read {0}. Is it a complete PDF?"))
		if scripted:
			# Frappe refuses to store such a PDF at all
			self.refuse(_("{0} contains scripts. Attach a plain PDF."))
		return reader

	def read_docx(self) -> DocumentText:
		self.check_docx_package()
		import docx
		from docx.table import Table

		try:
			document = docx.Document(io.BytesIO(self.content))
			blocks, size = [], 0
			for block in document.iter_inner_content():
				text = table_text(block) if isinstance(block, Table) else block.text
				blocks.append(text)
				size += len(text) + 1
				if size > MAX_CHARS:
					break
		except Exception:
			self.refuse(_("Couldn't read {0}. Is it a Word document (.docx)?"))
		text = tidy("\n".join(blocks))
		return DocumentText(text[:MAX_CHARS], truncated=size > MAX_CHARS)

	def check_docx_package(self) -> None:
		try:
			with zipfile.ZipFile(io.BytesIO(self.content)) as package:
				entries = package.infolist()
		except (zipfile.BadZipFile, ValueError):
			self.refuse(_("{0} isn't a Word document (.docx)."))
		if "word/document.xml" not in {entry.filename for entry in entries}:
			self.refuse(_("{0} isn't a Word document (.docx)."))
		if len(entries) > MAX_DOCX_ENTRIES or sum(entry.file_size for entry in entries) > MAX_DOCX_UNPACKED:
			self.refuse(_("{0} unpacks to more than Bob reads. Attach a smaller document."))

	def read_text(self) -> DocumentText:
		# UTF-16 (Excel's "Unicode text") is full of NULs; so is a binary file renamed .txt
		if b"\x00" in self.content:
			self.refuse(_("{0} isn't UTF-8 text. Save it as UTF-8 and attach it again."))
		try:
			text = tidy(self.content.decode("utf-8-sig"))
		except UnicodeDecodeError:
			self.refuse(_("{0} isn't UTF-8 text. Save it as UTF-8 and attach it again."))
		return DocumentText(text[:MAX_CHARS], truncated=len(text) > MAX_CHARS)

	def refuse(self, message: str):
		frappe.throw(message.format(self.name))


def render_pages(content: bytes, count: int) -> list[str]:
	"""The first `count` pages of a PDF as WebP data URIs, each PAGE_EDGE px on its long edge."""
	import pypdfium2

	urls = []
	with PDFIUM_LOCK:
		pdf = pypdfium2.PdfDocument(content)
		try:
			for index in range(min(count, len(pdf))):
				page = pdf[index]
				try:
					width, height = page.get_size()
					image = page.render(scale=min(PAGE_EDGE / max(width, height, 1), 4)).to_pil()
				finally:
					page.close()
				urls.append(webp_data_url(image.convert("RGB")))
		finally:
			pdf.close()
	return urls


def page_text(page) -> str:
	# one malformed page is no reason to lose the rest
	try:
		return page.extract_text() or ""
	except Exception:
		return ""


def table_text(table) -> str:
	"""A Word table a row to a line, its cells between bars. A merged cell is listed once."""
	lines = []
	for row in table.rows:
		cells = []
		for cell in row.cells:
			if not cells or cell._tc is not cells[-1]._tc:
				cells.append(cell)
		lines.append(" | ".join(cell.text.strip() for cell in cells))
	return "\n".join(lines)


def tidy(text: str) -> str:
	text = CONTROL_CHARS.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
	return BLANK_RUNS.sub("\n\n", text).strip()


def webp_data_url(image) -> str:
	buffer = io.BytesIO()
	image.save(buffer, "WEBP", quality=80)
	return f"data:image/webp;base64,{base64.b64encode(buffer.getvalue()).decode()}"
