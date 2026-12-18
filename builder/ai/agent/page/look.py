"""The turn's one look at what its edits changed, before a reply on them closes the turn. The
server takes it with no model call: it renders the page, finds the changed blocks on it, and
attaches them cropped at desktop and mobile width, so the model sees them in the one round it
needs to decide whether the reply stands."""

import base64
import logging
from io import BytesIO
from typing import TYPE_CHECKING

import frappe

from builder.ai.agent.render_check import RULE, RenderedBlock, lineage, style_signature

if TYPE_CHECKING:
	from builder.ai.agent.page.workspace import PageWorkspace
	from builder.ai.agent.registry import ToolContext

logger = frappe.logger("builder.ai.agent.look")
logger.setLevel(logging.INFO)

VIEWS = ("desktop", "mobile")
# Page above and below the changed blocks, so the look shows them in place.
MARGIN = 160
LOOK_NOTE = (
	"LOOK before your reply goes out: these edits changed how the page looks, so the blocks they "
	"changed are attached below, at desktop and mobile width, for your eyes only. If they look the "
	"way you meant, end the turn with no tool call and no text, and your reply goes out as you wrote "
	"it (text you write now replaces it). If not, fix them with edit_page and give the reply again "
	"with that edit."
)


class EditLook:
	def __init__(self, workspace: "PageWorkspace", turn: "ToolContext"):
		self.workspace = workspace
		self.turn = turn

	def take(self, block_ids: list[str]) -> str:
		"""The note for the model, or "" when the blocks couldn't be found or captured."""
		try:
			return self.capture(block_ids)
		except Exception:
			logger.warning("look: could not look at %s", block_ids, exc_info=True)
			return ""

	def capture(self, block_ids: list[str]) -> str:
		from builder.ai.agent.artifact import may_reach_web
		from builder.ai.agent.tools.capture import Capture
		from builder.ai.agent.tools.preview import contrast_note

		page = frappe.get_doc("Builder Page", self.workspace.page_id)
		scheme = self.workspace.canvas_theme or "light"
		markup = page.get_preview_html(color_scheme=scheme)
		scope = Locator(self.workspace.tree, markup).selector(block_ids)
		if not scope:
			logger.info("look: none of %s found on the rendered page", block_ids)
			return ""
		capture = Capture(markup, VIEWS, block_external=not may_reach_web(self.turn), scope=scope).run()
		title = page.page_title or page.name
		captions = {
			view: f"The blocks your edits changed on '{title}' ({view}, {scheme} mode):" for view in VIEWS
		}
		if not [view for view in capture.spans if self.attach(capture, view, captions[view])]:
			return ""
		return LOOK_NOTE + contrast_note(capture.unreadable)

	def attach(self, capture, view: str, caption: str) -> bool:
		from builder.ai.agent.tools.preview import MAX_IMAGE_BYTES

		image = crop(capture.images[view], capture.spans[view], view)
		if not image or len(image) > MAX_IMAGE_BYTES:
			return False
		self.turn.pending_images.append(
			{"caption": caption, "data_url": "data:image/webp;base64," + base64.b64encode(image).decode()}
		)
		return True


class Locator:
	"""Finds the working tree's blocks on a rendered page by their style rules. A block whose
	rules another block shares is found inside the nearest ancestor whose rules are its own."""

	def __init__(self, tree, markup: str):
		self.tree = tree
		self.classes: dict[frozenset, list[str]] = {}
		rules: dict[str, dict] = {}
		for m in RULE.finditer(markup):
			bodies = rules.setdefault(m.group(2), {})
			key = (m.group(1), m.group(3) or "")
			bodies[key] = bodies.get(key, "") + m.group(4)
		for name, bodies in rules.items():
			self.classes.setdefault(style_signature(bodies), []).append(name)

	def selector(self, block_ids: list[str]) -> str:
		"""A selector for every block found, or "" when none was."""
		return ", ".join(dict.fromkeys(found for block_id in block_ids if (found := self.find(block_id))))

	def find(self, block_id: str) -> str | None:
		chain = lineage(self.tree.root, block_id)
		own = self.matches(block_id)
		if len(own) == 1:
			return f".{own[0]}"
		for ancestor in reversed(chain[:-1]):
			if len(found := self.matches(ancestor["blockId"])) == 1:
				return f".{found[0]} :is({', '.join('.' + name for name in own)})" if own else f".{found[0]}"
		return None

	def matches(self, block_id: str) -> list[str]:
		"""The page's style classes with this block's rules."""
		try:
			shown = RenderedBlock.of(self.tree, block_id)
		except Exception:
			logger.warning("look: could not render %s", block_id, exc_info=True)
			return []
		signature = shown.signature if shown else frozenset()
		return self.classes.get(signature, []) if signature else []


def crop(image: bytes, span: tuple[float, float], view: str) -> bytes | None:
	"""The changed blocks with some page around them: at least a screenful, at most a tile."""
	from PIL import Image

	from builder.ai.agent.tools.capture import VIEWPORTS
	from builder.ai.agent.tools.preview import TILE_HEIGHT

	im = Image.open(BytesIO(image)).convert("RGB")
	top = max(0, int(span[0]) - MARGIN)
	bottom = min(im.height, top + TILE_HEIGHT, max(int(span[1]) + MARGIN, top + VIEWPORTS[view][1]))
	if bottom <= top:
		return None
	buffer = BytesIO()
	im.crop((0, top, im.width, bottom)).save(buffer, "WEBP", quality=80)
	return buffer.getvalue()
