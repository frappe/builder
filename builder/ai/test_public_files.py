import base64
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import llm
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.page_changes import PageChanges, apply_page_changes
from builder.ai.agent.tools.settings import set_page_settings
from builder.ai.agent.tree import WorkingTree
from builder.ai.attachments import AttachedImage
from builder.ai.page_writer import load_page_root, persist_page
from builder.ai.public_files import COPY_PREFIX, FOLDER, publish_attachments
from builder.ai.screen import ScreenContext
from builder.ai.session import AISession, page_home
from builder.ai.test_attached_images import PNG_BYTES
from builder.ai.test_page_changes import ScriptedModel, heading, make_page


def attach() -> tuple[str, bytes]:
	"""A new chat attachment's address and bytes. The bytes are its own: a file with the same
	content as an earlier one would take that one's address."""
	content = PNG_BYTES + frappe.generate_hash(length=8).encode()
	image = AttachedImage(data=f"data:image/png;base64,{base64.b64encode(content).decode()}")
	image.save()
	return image.url, content


def private_file(file_name: str, folder: str = FOLDER) -> str:
	content = PNG_BYTES + frappe.generate_hash(length=8).encode()
	doc = {"doctype": "File", "file_name": file_name, "is_private": 1, "folder": folder, "content": content}
	return frappe.get_doc(doc).insert().file_url


def make_user(email: str) -> str:
	return frappe.db.get_value("User", {"email": email}) or (
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Perm"})
		.insert(ignore_permissions=True)
		.name
	)


def public_copies() -> int:
	return frappe.db.count("File", {"file_name": ("like", f"{COPY_PREFIX}%"), "is_private": 0})


class TestPublicFiles(IntegrationTestCase):
	def setUp(self):
		self.url, self.content = attach()
		self.tag = frappe.generate_hash(length=6)

	def assertPublicCopy(self, url: str):
		self.assertTrue(url.startswith("/files/"), url)
		copy = frappe.get_doc("File", {"file_url": url})
		self.assertEqual((copy.is_private, copy.folder), (0, FOLDER))
		self.assertEqual(copy.get_content(encodings=[]), self.content)

	def test_generated_markup_places_a_public_copy_with_the_same_bytes(self):
		page = make_page("Generated", f"pub-gen-{self.tag}", [])

		root, _ = persist_page(page, f"section\n  img [src={self.url}]\n")

		src = root["children"][0]["attributes"]["src"]
		self.assertPublicCopy(src)
		self.assertEqual(load_page_root(page)["children"][0]["attributes"]["src"], src)
		# the chat keeps its private file
		attachment = frappe.get_doc("File", {"file_url": self.url})
		self.assertEqual(attachment.is_private, 1)
		self.assertEqual(attachment.get_content(encodings=[]), self.content)

	def test_a_block_edit_mirrors_the_public_copy_to_the_canvas(self):
		page = make_page("Edited", f"pub-edit-{self.tag}", [heading("pubhead1", "Hello")])
		runner = AgentRunner(
			"put my photo under the heading",
			"m",
			"k",
			workspace=PageWorkspace(ScreenContext(page_home(page))),
			session_id=AISession.create().name,
		)
		events = []
		model = ScriptedModel([("edit_page", {"ops": f"add @root\n  img [src={self.url}]"})], "Added.")
		with (
			patch.object(llm, "complete_with_tools", model),
			patch(
				"frappe.publish_realtime", lambda event, message, **kwargs: events.append((event, message))
			),
			patch.object(AgentRunner, "maybe_name_session"),
		):
			runner.run()

		[batch] = [message for event, message in events if event.startswith("ai_chat_tool_batch")]
		mirrored = batch["operations"][0]["args"]["block_json"]["attributes"]["src"]
		self.assertPublicCopy(mirrored)
		self.assertEqual(load_page_root(page)["children"][-1]["attributes"]["src"], mirrored)

	def test_every_address_form_in_css_and_html_gets_the_copy(self):
		tree = WorkingTree({"blockId": "root", "element": "div", "children": [heading("pubhead2", "Hi")]})
		args = {
			"block_id": "pubhead2",
			"base_styles": {"backgroundImage": f"url('https://acme.example.com{self.url}')"},
			"inner_html": f'<img src="/acme{self.url}"> <img src="/s/acme{self.url}">. See {self.url}.',
		}

		tree.apply("update_block", args)

		block = tree.resolve("pubhead2")
		public = block["baseStyles"]["backgroundImage"][len("url('") : -len("')")]
		self.assertPublicCopy(public)
		self.assertEqual(block["innerHTML"], f'<img src="{public}"> <img src="{public}">. See {public}.')
		# the args the canvas mirrors carry what the tree holds
		self.assertEqual(args["base_styles"]["backgroundImage"], f"url('{public}')")

	def test_the_meta_image_gets_the_copy(self):
		page = make_page("Shared", f"pub-meta-{self.tag}", [])

		set_page_settings(SimpleNamespace(workspace=SimpleNamespace(page_id=page)), {"meta_image": self.url})

		self.assertPublicCopy(frappe.db.get_value("Builder Page", page, "meta_image"))

	def test_a_private_file_that_is_no_chat_attachment_stays_as_written(self):
		before = public_copies()
		upload = private_file(f"contract-{self.tag}.png")
		misplaced = private_file(f"ai-attachment-{self.tag}.png", folder="Home")
		text = f"img [src={upload}] {{background-image:url({misplaced})}}"

		self.assertEqual(publish_attachments(text), text)
		self.assertEqual(public_copies(), before)

	def test_an_attachment_the_user_cannot_read_stays_as_written(self):
		owner, other = make_user("pub-owner@example.com"), make_user("pub-other@example.com")
		try:
			frappe.set_user(owner)
			url, _ = attach()
			text = f"img [src={url}]"
			frappe.set_user(other)
			self.assertEqual(publish_attachments(text), text)
			frappe.set_user(owner)
			self.assertNotEqual(publish_attachments(text), text)
		finally:
			frappe.set_user("Administrator")

	def test_placing_the_same_attachment_twice_reuses_one_public_copy(self):
		first = publish_attachments({"src": self.url, "darkSrc": self.url})
		second = publish_attachments(f"url({self.url})")

		self.assertEqual(first["src"], first["darkSrc"])
		self.assertEqual(second, f"url({first['src']})")
		self.assertEqual(frappe.db.count("File", {"file_url": first["src"]}), 1)

	def test_a_data_script_held_for_another_page_publishes_only_on_the_users_ok(self):
		page = make_page("About", f"pub-held-{self.tag}", [heading("pubhead3", "About us")])
		changes = PageChanges()
		before = public_copies()

		changes.set_fields(page, {"page_data_script": f"data.photo = '{self.url}'"})
		self.assertEqual(public_copies(), before)

		apply_page_changes(changes.payload())
		script = frappe.db.get_value("Builder Page", page, "page_data_script")
		self.assertPublicCopy(script.split("'")[1])
