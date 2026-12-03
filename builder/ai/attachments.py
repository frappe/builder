"""Images the user attaches to one chat turn.

The editor sends pasted or picked images, and frames it sampled from an attached
video: few models Bob drives read video, but every vision model reads its frames.
An SVG comes as the raster the editor drew from it, which is what the model sees,
and as its own markup, kept as a cleaned file of its own so Bob can place the vector.
"""

import base64
import logging
import math

import frappe
from frappe import _

from builder.ai.block_codec import BlockCodec
from builder.ai.svg_sanitizer import SVGSanitizer

logger = frappe.logger("builder.ai.attachments")
logger.setLevel(logging.INFO)

# What vision models read and all read_site_image hands back on a later turn. The file an image is saved
# as takes its name from the type; an SVG's original is the one other image type kept, under its own name.
MEDIA_TYPES = ("png", "jpeg", "webp", "gif")
# A frame's time in a video, in seconds; the editor takes frames from videos of up to two minutes.
MAX_FRAME_AT = 24 * 60 * 60
# What placing an attachment on the page does, said once in a turn that carries one.
PLACING_NOTE = (
	"\n\n(Attached files are private to this chat: placing one on the page publishes a copy of it.)"
)


def media_type(data_url: str) -> str:
	"""The image type a data URI names: `png` for data:image/png;base64,..."""
	return data_url.split(",", 1)[0].split(";", 1)[0].removeprefix("data:image/").lower()


class AttachedImage:
	def __init__(
		self,
		data: str = "",
		url: str = "",
		video: str = "",
		at: float | None = None,
		svg: str = "",
		svg_url: str = "",
		document: str = "",
		page: int | None = None,
	):
		self.data = data  # the data URI, only on the turn it was sent
		self.url = url  # the saved file, or a legacy inline data URI
		self.video = video
		self.at = at
		self.svg = svg  # an SVG's cleaned markup, only on the turn it was sent
		self.svg_url = svg_url  # ...and the file it is saved as
		self.document = document  # a page of a scanned PDF, by the PDF's name
		self.page = page

	@classmethod
	def from_dict(cls, d: dict) -> "AttachedImage":
		video = str(d.get("video") or "")[:140]
		document = str(d.get("document") or "")[:140]
		svg_url = str(d.get("svg_url") or "")
		return cls(
			d.get("data") or "",
			d.get("url") or "",
			video,
			frame_at(d.get("at")),
			svg_url=svg_url if svg_url.startswith("/") else "",
			document=document,
			page=page_number(d.get("page")) if document else None,
		)

	@property
	def saved(self) -> bool:
		return self.url.startswith("/")

	def to_dict(self, with_data: bool = False) -> dict:
		d = {"url": self.url or self.data}
		if with_data:
			d["data"] = self.data
		if self.video:
			d.update(video=self.video, at=self.at)
		if self.document:
			d.update(document=self.document, page=self.page)
		if self.svg_url:
			d["svg_url"] = self.svg_url
		return d

	def label(self, number: int) -> str:
		where = [f"saved at {self.url}"] if self.saved else []
		if self.svg_url:
			where.append(f"original SVG at {self.svg_url}")
		name = self.name(number)
		return f"{name} ({'; '.join(where)})" if where else name

	def name(self, number: int) -> str:
		if self.video:
			return f"Frame at {self.timestamp()} of {self.video}"
		if self.document:
			return f"Page {self.page} of {self.document}"
		return f"Image {number}"

	def timestamp(self) -> str:
		seconds = int(float(self.at or 0))
		return f"{seconds // 60}:{seconds % 60:02d}"

	def save(self) -> None:
		"""Persist as a site file. The data URI only lives for the turn it was sent on;
		the file is what later turns replay and briefs reference. Private: it belongs
		to the chat (a mock may be confidential), and every reader — replay, brief
		attachment, the chat thumbnail — goes through permissioned paths."""
		try:
			content = base64.b64decode(self.data.split(";base64,", 1)[1])
			self.url = save_private_file(content, media_type(self.data))
		except Exception:
			logger.warning("could not save the attached image as a file", exc_info=True)
		if self.svg:
			try:
				self.svg_url = save_private_file(self.svg.encode(), "svg")
			except Exception:
				logger.warning("could not save the attached SVG as a file", exc_info=True)

	def inline_url(self) -> str | None:
		"""What a provider can read: the provider can't fetch this host, so a site
		file is inlined as a data URL. Always the raster, never an SVG's original."""
		if self.data:
			return self.data
		if self.url.startswith("data:image/"):
			return self.url
		if self.url.startswith(("/files/", "/private/files/")):
			from builder.ai.agent.artifact import read_site_image

			return read_site_image(self.url)
		return None


def frame_at(value) -> float | None:
	"""A frame's time as the request or a stored message gives it, or None when it is no time a video has:
	JSON can carry Infinity and NaN, and a label made from either would fail every later turn's replay."""
	if isinstance(value, bool) or not isinstance(value, int | float):
		return None
	return float(value) if math.isfinite(value) and 0 <= value <= MAX_FRAME_AT else None


def page_number(value) -> int | None:
	if isinstance(value, bool) or not isinstance(value, int):
		return None
	return value if 0 < value <= 100_000 else None


class TurnImages:
	# Twelve images and the eight frames of one video, as the editor caps them.
	MAX_IMAGES = 20
	# A provider rejects an oversized request outright (Anthropic: 32 MB), and a turn's request also
	# carries the images it replays. The editor's images are WebP or JPEG at most 1568 px, mostly well
	# under 1 MB, so twenty of them fit.
	MAX_TOTAL_BYTES = 20 * 1024 * 1024

	def __init__(self, images: list[AttachedImage] | None = None):
		self.images = images or []

	def __bool__(self) -> bool:
		return bool(self.images)

	def __len__(self) -> int:
		return len(self.images)

	@classmethod
	def from_request(cls, images: list | None) -> "TurnImages":
		images = [i for i in images or [] if isinstance(i, dict) and i.get("data")]
		if len(images) > cls.MAX_IMAGES:
			frappe.throw(_("Attach at most {0} images to a message.").format(cls.MAX_IMAGES))
		if sum(len(i["data"]) + len(svg_markup(i)) for i in images) > cls.MAX_TOTAL_BYTES:
			frappe.throw(_("These attachments are too large to send together. Remove some and try again."))
		for i in images:
			BlockCodec.validate_image_data(i["data"])
			if media_type(i["data"]) not in MEDIA_TYPES:
				frappe.throw(_("Attach images as PNG, JPEG, WebP or GIF."))
		return cls([cls.requested(i) for i in images])

	@staticmethod
	def requested(i: dict) -> AttachedImage:
		# The addresses are the server's to assign once saved, never the client's; a PDF's pages are the
		# server's to render.
		image = AttachedImage.from_dict({"data": i["data"], "video": i.get("video"), "at": i.get("at")})
		if markup := svg_markup(i):
			image.svg = SVGSanitizer.clean(markup)
		return image

	@classmethod
	def from_payload(cls, images: list | None) -> "TurnImages":
		return cls([AttachedImage.from_dict(i) for i in images or []])

	@classmethod
	def from_metadata(cls, meta: dict) -> "TurnImages":
		if legacy := meta.get("attachedImageUrl"):
			return cls([AttachedImage(url=legacy)])
		return cls.from_payload(meta.get("attachedImages"))

	def save(self) -> None:
		for image in self.images:
			image.save()

	def metadata(self) -> list[dict]:
		return [image.to_dict() for image in self.images]

	def payload(self) -> list[dict]:
		"""What the turn's job is queued with: a saved image by its address, which the job reads back as a
		later turn's replay does, and only one that could not be saved by its data. A message's images are up
		to 20 MB of data, and the queue keeps a finished job for minutes and a failed one for days."""
		return [image.to_dict(with_data=not image.saved) for image in self.images]

	def first(self, count: int) -> "TurnImages":
		return TurnImages(self.images[:count])

	def file_urls(self) -> set[str]:
		return {image.url for image in self.images if image.saved}

	def parts(self) -> list[dict]:
		"""Provider content parts, each image after a label naming it, so the model
		can tell video frames from separate images and refer to either by address."""
		parts = []
		for number, image in enumerate(self.images, 1):
			if url := image.inline_url():
				parts.append({"type": "text", "text": image.label(number)})
				parts.append({"type": "image_url", "image_url": {"url": url}})
		return parts

	def brief_note(self) -> str:
		"""The images ride as parts; a brief can only carry an image into the
		generation step by its address."""
		if not self.file_urls():
			return ""
		return (
			"\n\n(When an attached image should guide a build, carry its exact saved url in the "
			"brief on its own line: REFERENCE IMAGE: <url>)"
		)


def svg_markup(requested: dict) -> str:
	markup = requested.get("svg")
	return markup if isinstance(markup, str) else ""


def save_private_file(content: bytes, ext: str) -> str:
	"""Save `content` as a private File named like every chat attachment, and return its address."""
	file = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"ai-attachment-{frappe.generate_hash(length=10)}.{ext}",
			"is_private": 1,
			"folder": "Home/Builder Uploads",
			"content": content,
		}
	).insert(ignore_permissions=True)
	return file.file_url
