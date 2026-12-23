import base64
import io
import json
import zipfile
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import api, document_text
from builder.ai.agent.artifact import generate_page_markup
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.documents import AttachedDocument, TurnDocuments
from builder.ai.file_kinds import attachable
from builder.ai.models import ModelRegistry
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.site_key import CHARS_PER_TOKEN, DEFAULT_COMPLETION_TOKENS, IMAGE_TOKENS
from builder.ai.test_agent_jobs import chat_session
from builder.ai.test_attached_images import DATA_URL
from builder.ai.test_llm import OPENROUTER_MODEL as MODEL
from builder.ai.test_turns import RoomMeter, TurnsTestCase

MENU = "Fresh bread and pastries baked every morning"


def make_pdf(*pages: str, catalog: str = "") -> bytes:
	"""A PDF with a page per text, each in Helvetica; an empty text makes a page with no text layer."""
	count = len(pages)
	kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
	objects = [
		f"<< /Type /Catalog /Pages 2 0 R {catalog}>>",
		f"<< /Type /Pages /Kids [{kids}] /Count {count} >>",
		"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
	]
	for i, text in enumerate(pages):
		stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET" if text else ""
		objects.append(
			"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
			f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
		)
		objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
	out, offsets = b"%PDF-1.4\n", []
	for number, body in enumerate(objects, 1):
		offsets.append(len(out))
		out += f"{number} 0 obj\n{body}\nendobj\n".encode()
	xref = len(out)
	out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
	out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
	out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
	return out


def make_docx() -> bytes:
	import docx

	document = docx.Document()
	document.add_paragraph("Our story")
	table = document.add_table(rows=2, cols=2)
	table.cell(0, 0).text, table.cell(0, 1).text = "Bread", "4"
	table.cell(1, 0).text, table.cell(1, 1).text = "Cake", "6"
	buffer = io.BytesIO()
	document.save(buffer)
	return buffer.getvalue()


def request(name: str, content: bytes, mime: str = "application/octet-stream") -> dict:
	return {"name": name, "data": f"data:{mime};base64,{base64.b64encode(content).decode()}"}


def font(family: str = "", name: str = "brand.woff2") -> dict:
	"""A WOFF2 font as the editor sends it, with bytes of its own, and the name it read from inside it."""
	sent = request(name, b"wOF2" + frappe.generate_hash().encode(), "font/woff2")
	return {**sent, "facts": {"family": family}} if family else sent


def read(name: str, content: bytes, vision: bool = False) -> AttachedDocument:
	return TurnDocuments.from_request([request(name, content)], vision=vision).documents[0]


def user_row(*documents: dict) -> dict:
	return {
		"role": "user",
		"content": "hi",
		"metadata_json": json.dumps({"attachedDocuments": list(documents)}),
	}


class TestReadingDocuments(IntegrationTestCase):
	def test_each_kind_is_read_as_text(self):
		pdf = read("menu.pdf", make_pdf(MENU, "Coffee and tea"))
		self.assertEqual((pdf.kind, pdf.pages, pdf.scanned), ("pdf", 2, False))
		self.assertIn(MENU, pdf.text)
		self.assertIn("[Page 2]\nCoffee and tea", pdf.text)
		docx = read("about.docx", make_docx())
		self.assertEqual(docx.kind, "docx")
		self.assertEqual(docx.text, "Our story\nBread | 4\nCake | 6")
		for name, kind in (("notes.txt", "txt"), ("README.md", "md"), ("a.markdown", "md"), ("p.CSV", "csv")):
			with self.subTest(name=name):
				document = read(name, "﻿name,price\r\nBread,4 €\r\n".encode())
				self.assertEqual((document.kind, document.text), (kind, "name,price\nBread,4 €"))

	def test_a_file_that_is_not_what_its_name_says_is_refused(self):
		no_body = io.BytesIO()
		with zipfile.ZipFile(no_body, "w") as package:
			package.writestr("[Content_Types].xml", "<Types/>")
		for name, content in (
			("menu.pdf", make_docx()),
			("cv.docx", make_pdf(MENU)),
			("cv.docx", no_body.getvalue()),
			("notes.txt", "café".encode("latin-1")),
			("prices.csv", "name,price".encode("utf-16")),
			("menu.pdf", b"%PDF-1.4 and nothing else"),
		):
			with self.subTest(name=name), self.assertRaises(frappe.ValidationError):
				read(name, content)

	def test_only_the_kinds_bob_reads_are_taken(self):
		for name in ("page.html", "README", "letter.doc", "logo.svg", "book.epub"):
			with self.subTest(name=name), self.assertRaises(frappe.ValidationError):
				read(name, b"hello")

	def test_a_docx_that_unpacks_past_the_cap_is_refused_before_it_is_opened(self):
		content = make_docx()
		with (
			patch.object(document_text, "MAX_DOCX_UNPACKED", 1000),
			patch("docx.Document") as opened,
			self.assertRaises(frappe.ValidationError),
		):
			read("bomb.docx", content)
		opened.assert_not_called()

	def test_a_password_protected_pdf_is_refused(self):
		from pypdf import PdfWriter

		writer = PdfWriter()
		writer.add_blank_page(612, 792)
		writer.encrypt("secret", algorithm="AES-128")
		locked = io.BytesIO()
		writer.write(locked)
		with self.assertRaises(frappe.ValidationError) as refused:
			read("locked.pdf", locked.getvalue())
		self.assertIn("password", str(refused.exception))

	def test_a_pdf_with_scripts_is_refused(self):
		scripted = make_pdf(MENU, catalog="/OpenAction << /S /JavaScript /JS (app.alert(1)) >> ")
		with self.assertRaises(frappe.ValidationError) as refused:
			read("menu.pdf", scripted)
		self.assertIn("scripts", str(refused.exception))


class TestDocumentCaps(IntegrationTestCase):
	def test_a_message_takes_so_many_documents(self):
		documents = [request(f"n{i}.txt", b"hi") for i in range(TurnDocuments.MAX_DOCUMENTS + 1)]
		with self.assertRaises(frappe.ValidationError):
			TurnDocuments.from_request(documents, vision=False)
		self.assertTrue(TurnDocuments.from_request(documents[:-1], vision=False))

	def test_a_document_and_a_message_have_a_size_cap(self):
		megabyte = 1024 * 1024
		with self.assertRaises(frappe.ValidationError) as refused:
			TurnDocuments.from_request([request("big.txt", b"a" * (10 * megabyte + 1))], vision=False)
		self.assertIn("over 10 MB", str(refused.exception))
		with self.assertRaises(frappe.ValidationError):
			TurnDocuments.from_request([request(f"{i}.txt", b"a" * 8 * megabyte) for i in range(2)], False)

	def test_text_is_capped_per_document_and_per_message(self):
		cap = document_text.MAX_CHARS
		[long] = TurnDocuments.from_request([request("long.txt", b"a" * (cap + 10))], vision=False).documents
		self.assertEqual((len(long.text), long.truncated), (cap, True))
		turn = TurnDocuments.from_request([request(f"{i}.txt", b"a" * cap) for i in range(3)], vision=False)
		self.assertEqual(turn.chars(), TurnDocuments.MAX_CHARS)
		self.assertEqual([len(d.text) for d in turn.documents], [cap, cap, 0])
		self.assertTrue(turn.documents[2].truncated)

	def test_a_long_pdf_is_read_up_to_the_page_cap(self):
		pages = document_text.MAX_PDF_PAGES + 10
		document = read("brochure.pdf", make_pdf(*[MENU] * pages))
		self.assertEqual((document.pages, document.pages_read, document.truncated), (pages, 50, True))
		self.assertIn(f"pages 1-50 of {pages}", document.shown(1, 10**6))


class TestScannedPDFs(IntegrationTestCase):
	def test_a_scan_is_refused_to_a_model_that_cannot_see_it(self):
		with self.assertRaises(frappe.ValidationError) as refused:
			read("scan.pdf", make_pdf("", "12"))
		self.assertIn("no text layer", str(refused.exception))

	def test_a_vision_model_gets_a_scan_s_first_pages_as_images(self):
		turn = TurnDocuments.from_request([request("scan.pdf", make_pdf(*[""] * 6))], vision=True)
		[scan] = turn.documents
		images = turn.page_images()
		self.assertEqual(len(images), TurnDocuments.SCANNED_PAGES)
		self.assertTrue(images[0].data.startswith("data:image/webp;base64,"))
		self.assertEqual(images[1].label(2), "Page 2 of scan.pdf")
		self.assertEqual((scan.text, scan.pages_shown), ("", TurnDocuments.SCANNED_PAGES))
		self.assertIn("no text layer (a scan): pages 1-4 are attached as images", scan.shown(1, 10**6))

	def test_the_scanned_pages_a_message_carries_are_capped_across_its_documents(self):
		scans = [request(f"scan{i}.pdf", make_pdf("", "")) for i in range(3)]
		turn = TurnDocuments.from_request(scans, vision=True)
		self.assertEqual([d.pages_shown for d in turn.documents], [2, 2, 0])
		self.assertIn("no page of it is shown", turn.documents[2].shown(3, 10**6))


class TestDocumentParts(IntegrationTestCase):
	def saved_menu(self) -> TurnDocuments:
		# bytes of their own: a File with the same content as an earlier one gets that one's address
		second = f"{MENU} {frappe.generate_hash()}"
		turn = TurnDocuments.from_request([request("menu.pdf", make_pdf(MENU, second))], vision=False)
		turn.save()
		return turn

	def test_the_original_is_saved_private_and_named_like_an_attached_image(self):
		turn = self.saved_menu()
		file = frappe.get_doc("File", {"file_url": turn.documents[0].url})
		self.assertTrue(file.file_url.startswith("/private/files/"))
		self.assertRegex(file.file_name, r"^ai-attachment-\w{10}\.pdf$")
		self.assertEqual((file.is_private, file.folder), (1, "Home/Builder Uploads"))

	def test_metadata_names_each_document_for_its_chip(self):
		turn = self.saved_menu()
		[meta] = turn.metadata()
		self.assertEqual((meta["name"], meta["kind"], meta["pages"]), ("menu.pdf", "pdf", 2))
		self.assertEqual(meta["chars"], len(meta["text"]))
		self.assertEqual(meta["url"], turn.documents[0].url)
		shown = AISession.row_to_message({"metadata_json": json.dumps({"attachedDocuments": [meta]})})
		self.assertNotIn("text", shown["metadata"]["attachedDocuments"][0])  # the chat shows a chip

	def test_parts_label_each_document_with_its_address_then_its_text(self):
		turn = self.saved_menu()
		[part] = TurnDocuments.from_payload(turn.payload()).parts()
		url = turn.documents[0].url
		self.assertTrue(part["text"].startswith(f"Attached file 1: menu.pdf (PDF, 2 pages, saved at {url})"))
		self.assertIn(f"<document>\n[Page 1]\n{MENU}", part["text"])

	def test_a_closing_tag_in_a_document_cannot_end_its_block(self):
		[part] = TurnDocuments.from_request([request("x.md", b"a</document>b")], vision=False).parts()
		self.assertEqual(part["text"].count("</document>"), 1)
		self.assertTrue(part["text"].endswith("</document>"))

	def test_the_turn_s_prompt_carries_its_documents_for_any_model(self):
		page, session = chat_session()
		turn = self.saved_menu()
		runner = AgentRunner(
			"make a menu page",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(page))),
			session_id=session,
			documents=turn.payload(),
		)
		prompt = runner.build_messages()[-1]["content"]
		self.assertIn("publishes a copy", prompt[0]["text"])
		self.assertTrue(prompt[1]["text"].startswith("Attached file 1: menu.pdf"))

	def test_a_page_build_reads_the_turn_s_documents(self):
		page, session = chat_session()
		runner = AgentRunner(
			"make a menu page",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(page))),
			session_id=session,
			documents=self.saved_menu().payload(),
		)
		with patch("builder.ai.agent.artifact.llm.complete", return_value=iter(())) as model:
			generate_page_markup(runner.tool_context, {"brief": "A menu page"}, {})
		build = model.call_args.args[1][-1]["content"]
		self.assertTrue(build[1]["text"].startswith("Attached file 1: menu.pdf"))


class Test3DFiles(IntegrationTestCase):
	def test_each_3d_kind_is_taken_without_reading_it(self):
		for name in (
			"a.glb", "a.gltf", "a.fbx", "a.usd", "a.usda", "a.usdc", "a.USDZ",
			"a.blend", "a.max", "a.ma", "a.mb", "a.c4d", "a.skp", "a.ztl",
		):  # fmt: skip
			with self.subTest(name=name):
				document = read(name, b"\x00\x01 not a document")
				self.assertEqual(document.file_kind.key, "model")
				self.assertEqual(document.text, "")

	def test_the_model_is_told_what_the_file_is_and_where_it_is(self):
		# bytes of their own: a File with the same content as an earlier one gets that one's address
		turn = TurnDocuments.from_request(
			[request("chair.glb", frappe.generate_hash().encode())], vision=False
		)
		turn.save()
		[part] = TurnDocuments.from_payload(turn.payload()).parts()
		url = turn.documents[0].url
		self.assertTrue(
			part["text"].startswith(f"Attached file 1: chair.glb (glTF binary 3D model, saved at {url})")
		)
		self.assertIn("can't see inside it", part["text"])


class TestFonts(IntegrationTestCase):
	def attach(self, *fonts: dict) -> TurnDocuments:
		turn = TurnDocuments.from_request(list(fonts), vision=False)
		turn.save()
		return turn

	def family(self) -> str:
		return f"Brand Serif {frappe.generate_hash(length=6)}"

	def test_a_font_is_installed_under_the_name_it_gives_itself(self):
		family = self.family()
		turn = self.attach(font(family))
		url = frappe.db.get_value("User Font", {"font_name": family}, "font_file")
		self.assertRegex(url, r"^/files/ai-asset-\w+\.woff2$")  # visitors are guests
		self.assertEqual(turn.fonts(), {family: url})
		[part] = TurnDocuments.from_payload(turn.payload()).parts()
		self.assertTrue(
			part["text"].startswith("Attached file 1: brand.woff2 (WOFF2 font, saved at /private/")
		)
		self.assertIn(f'installed on this site as the font "{family}"', part["text"])

	def test_the_site_s_font_of_that_name_is_the_one_used(self):
		family = self.family()
		first = self.attach(font(family)).fonts()[family]
		self.assertEqual(self.attach(font(family)).fonts(), {family: first})
		self.assertEqual(frappe.db.count("User Font", {"font_name": family}), 1)

	def test_a_font_that_gives_no_name_is_named_after_its_file(self):
		self.assertEqual(read("Brand-Bold.ttf", b"\x00\x01\x00\x00 glyphs").facts["family"], "Brand-Bold")

	def test_a_font_s_name_cannot_break_out_of_the_page_s_css(self):
		[document] = TurnDocuments.from_request([font('Evil"; } body { color: red')], vision=False).documents
		self.assertEqual(document.facts["family"], "Evil body color red")

	def test_a_stored_message_s_facts_are_cleaned_by_their_kind(self):
		facts = {"family": 'Brand"', "font_file": "javascript:alert(1)", "other": 1}
		font = AttachedDocument.from_dict({"name": "a.woff2", "kind": "woff2", "facts": facts})
		self.assertEqual(font.facts, {"family": "Brand", "font_file": ""})
		model = AttachedDocument.from_dict({"name": "a.glb", "kind": "glb", "facts": facts})
		self.assertEqual(model.facts, {})
		elsewhere = {"family": "Brand", "font_file": "//evil.example/a.woff2"}
		font = AttachedDocument.from_dict({"name": "a.woff2", "kind": "woff2", "facts": elsewhere})
		self.assertEqual(font.facts["font_file"], "")

	def test_a_file_that_is_no_font_is_refused(self):
		for name in ("a.woff2", "a.woff", "a.ttf", "a.otf"):
			with self.subTest(name=name), self.assertRaises(frappe.ValidationError):
				read(name, b"<html><script>alert(1)</script></html>")

	def test_a_font_the_user_may_not_install_is_kept_and_the_model_told_so(self):
		family = self.family()
		with patch.object(frappe, "has_permission", return_value=False):
			turn = self.attach(font(family))
		self.assertFalse(frappe.db.exists("User Font", {"font_name": family}))
		self.assertTrue(turn.documents[0].url)
		self.assertEqual(turn.fonts(), {})
		[part] = TurnDocuments.from_payload(turn.payload()).parts()
		self.assertIn("couldn't be installed", part["text"])

	def test_a_message_says_what_bob_takes(self):
		self.assertEqual(attachable(), "documents, 3D files or fonts")


class TestDocumentReplay(IntegrationTestCase):
	def session(self) -> AISession:
		return AISession(frappe.new_doc("Builder AI Session"))

	def test_replay_keeps_to_the_document_budget_newest_first(self):
		budget = AISession.DOCUMENT_REPLAY_CHARS
		old = {"name": "old.txt", "kind": "txt", "text": "o" * 100}
		middle = {"name": "middle.txt", "kind": "txt", "text": "m" * budget}
		new = {"name": "new.txt", "kind": "txt", "text": "n" * (budget - 10)}
		history = [user_row(old), {"role": "assistant", "content": "ok"}, user_row(middle), user_row(new)]
		replayed = self.session().documents_to_replay(history)
		self.assertEqual(set(replayed), {0, 2, 3})
		self.assertIn("n" * (budget - 10), replayed[3][0]["text"])
		self.assertIn("m" * 10 + "\n</document> It is cut short here for room.", replayed[2][0]["text"])
		self.assertNotIn("m" * 11, replayed[2][0]["text"])
		self.assertIn("left out here for room", replayed[0][0]["text"])

	def test_a_model_without_vision_still_gets_earlier_documents(self):
		_page, session_id = chat_session()
		session = AISession.get(session_id)
		meta = {"attachedDocuments": [{"name": "menu.md", "kind": "md", "text": MENU}]}
		session.append_message("user", "Use this menu", metadata=meta)
		session.append_message("assistant", "Done.")
		session.append_message("user", "Now the prices")  # the current turn, left out
		[sent, _reply] = session.build_context_messages(include_images=False)
		self.assertEqual(sent["content"][0]["text"], "Use this menu")
		self.assertIn(MENU, sent["content"][1]["text"])


class TestSendingDocuments(TurnsTestCase):
	def setUp(self):
		super().setUp()
		self.page, self.session = chat_session()
		self.enterContext(patch.object(ModelRegistry, "find", return_value=MODEL))
		self.enterContext(patch("builder.ai.api.resolve_api_key", return_value="sk-key"))
		self.enqueue = self.enterContext(patch("frappe.enqueue"))

	def test_a_model_without_vision_takes_documents_and_not_images(self):
		self.assertFalse(ModelRegistry.supports_vision(MODEL["name"]))
		api.run(
			"a menu page",
			{"home": page_home(self.page)},
			model=MODEL["name"],
			documents=[request("menu.md", MENU.encode())],
		)
		[document] = self.enqueue.call_args.kwargs["documents"]
		self.assertEqual((document["name"], document["text"]), ("menu.md", MENU))
		self.assertTrue(document["url"].startswith("/private/files/"))
		sent = AISession.get(self.enqueue.call_args.kwargs["session_id"]).get_messages()[-1]
		self.assertEqual(sent["metadata"]["attachedDocuments"][0]["name"], "menu.md")
		with self.assertRaises(frappe.ValidationError):
			api.run(
				"like this", {"home": page_home(self.page)}, model=MODEL["name"], images=[{"data": DATA_URL}]
			)

	def test_a_turn_without_documents_queues_none(self):
		api.run("hi", {"home": page_home(self.page)}, model=MODEL["name"])
		self.assertNotIn("documents", self.enqueue.call_args.kwargs)

	def test_the_allowance_must_have_room_for_the_documents_text(self):
		text = "a" * 30_000
		meter = RoomMeter(left=10**6)
		with (
			patch("builder.ai.site_key.is_site_key", return_value=True),
			patch("builder.ai.site_key.allowance", return_value=meter),
		):
			api.run(
				"read this",
				{"home": page_home(self.page)},
				model=MODEL["name"],
				documents=[request("a.txt", text.encode())],
			)
		held = api.text_as_images(len(text))
		self.assertGreaterEqual(held * IMAGE_TOKENS, len(text) / CHARS_PER_TOKEN)
		self.assertEqual(meter.holds, [held * IMAGE_TOKENS + DEFAULT_COMPLETION_TOKENS])

	def test_a_font_comes_back_for_the_editor_to_load_and_rides_to_the_turn(self):
		family = f"Brand Serif {frappe.generate_hash(length=6)}"
		response = api.run(
			"use my font", {"home": page_home(self.page)}, model=MODEL["name"], documents=[font(family)]
		)
		url = frappe.db.get_value("User Font", {"font_name": family}, "font_file")
		self.assertEqual(response["fonts"], {family: url})
		[document] = self.enqueue.call_args.kwargs["documents"]
		self.assertEqual(document["facts"], {"family": family, "font_file": url})
