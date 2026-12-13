"""Public copies of chat attachments that Bob places on a page.

A file the user attaches in Bob's chat is saved private (attachments.py), because a
reference mock may be confidential. Visitors to a live page are guests, so an
attachment Bob places on the page by its private address shows broken. Wherever
Bob's content enters a page, its attachment addresses are swapped for the address of
a public copy, and the chat keeps its private file. Only the chat's own attachments
that the user may read get a copy. Any other private file stays private, and its
address is left as written.
"""

import logging
import os
import re
from urllib.parse import unquote

import frappe
from frappe.core.doctype.file.utils import get_content_hash

logger = frappe.logger("builder.ai.public_files")
logger.setLevel(logging.INFO)

FOLDER = "Home/Builder Uploads"
ATTACHMENT_PREFIX = "ai-attachment-"
COPY_PREFIX = "ai-asset-"

# A private file's address as Bob may write it: /private/files/<name>, or /private/files/<blob>/<name>
# under storage v2. The origin and the editor's mount (/<sub> or /s/<sub> on frappe.page) that may
# come before it are swapped out too, since a live page can use neither. Any host is accepted
# because the editor's host is unknown to a background job. The path must still name an attachment
# of this site that the user may read.
PRIVATE_URL = re.compile(
	r"(?<![\w.~%/-])"
	r"(?:https?://[\w.-]+(?::\d+)?)?"
	r"(?:/[\w-]+){0,2}"
	r"(/private/files/(?:[0-9a-z]{10}/)?[^\s\"'()<>\[\]{}\\|`^?#&,;]+)"
)


def publish_attachments(value):
	"""`value` with every chat attachment it places swapped for its public copy. Dicts and lists
	are rewritten in place: the caller's own object is the one mirrored to the editor."""
	return AttachmentPublisher().rewrite(value)


class AttachmentPublisher:
	"""Rewrites one piece of content. An attachment it places several times is looked up once."""

	def __init__(self):
		self.copies: dict[str, str | None] = {}

	def rewrite(self, value):
		if isinstance(value, str):
			return self.rewrite_text(value)
		if isinstance(value, dict):
			for key, item in value.items():
				value[key] = self.rewrite(item)
		elif isinstance(value, list):
			value[:] = [self.rewrite(item) for item in value]
		return value

	def rewrite_text(self, text: str) -> str:
		if "/private/files/" not in text:
			return text
		return PRIVATE_URL.sub(self.swap, text)

	def swap(self, match: re.Match) -> str:
		# A sentence's full stop is not part of the address before it.
		path = match.group(1).rstrip(".")
		tail = match.group(1)[len(path) :]
		public = self.public_url(path)
		return public + tail if public else match.group(0)

	def public_url(self, private_url: str) -> str | None:
		if private_url not in self.copies:
			self.copies[private_url] = publish(private_url)
		return self.copies[private_url]


def publish(private_url: str) -> str | None:
	"""The address of a public copy of the attachment at `private_url`, made the first time it is
	placed. None when no attachment the user may read is there, or the copy can't be made."""
	attachment = readable_attachment(private_url)
	if attachment is None and (decoded := unquote(private_url)) != private_url:
		attachment = readable_attachment(decoded)
	if attachment is None or not may_make_public():
		return None
	# A failed insert must not take the edit down with it: the address is left as written, and on
	# Postgres a failed statement would otherwise abort the rest of the turn's transaction.
	frappe.db.savepoint("publish_attachment")
	try:
		return public_copy(attachment)
	except Exception:
		frappe.db.rollback(save_point="publish_attachment")
		logger.warning(f"could not publish the attachment at {private_url}", exc_info=True)
		return None


def readable_attachment(file_url: str):
	"""A chat attachment at `file_url` that the session user may read. Files with the same content
	share one address, so other users' files can sit at it too, and theirs are skipped."""
	names = frappe.get_all(
		"File",
		filters={
			"file_url": file_url,
			"is_private": 1,
			"folder": FOLDER,
			"file_name": ("like", f"{ATTACHMENT_PREFIX}%"),
		},
		pluck="name",
		order_by="creation",
		limit=20,
	)
	for name in names:
		file = frappe.get_doc("File", name)
		if file.has_permission("read"):
			return file
	return None


def may_make_public() -> bool:
	"""Whether this site lets the user make a file public. Frappe refuses the copy anyway when it
	doesn't, but only after it has written the copy's bytes to disk."""
	if not frappe.get_system_settings("only_allow_system_managers_to_upload_public_files"):
		return True
	return "System Manager" in frappe.get_roles()


def public_copy(attachment) -> str:
	"""The copy is named after the attachment's content, so placing the same content again, from
	this attachment or another one, finds the same copy."""
	# No encodings: a text file comes back as its bytes, not decoded, so the copy is byte-identical.
	content = attachment.get_content(encodings=[])
	if isinstance(content, str):
		content = content.encode()
	content_hash = attachment.content_hash or get_content_hash(content)
	extension = os.path.splitext(attachment.file_name)[1].lower()
	file_name = f"{COPY_PREFIX}{content_hash}{extension}"
	copy = {"file_name": file_name, "is_private": 0, "folder": FOLDER, "is_folder": 0}
	if existing := frappe.db.get_value("File", copy, "file_url"):
		return existing
	file = frappe.get_doc({"doctype": "File", **copy, "content": content})
	# the check that matters already ran: the user may read the attachment they place
	return file.insert(ignore_permissions=True).file_url
