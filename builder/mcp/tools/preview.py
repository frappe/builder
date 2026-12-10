"""Screenshots of a page's draft, through the renderer Bob's preview_page uses, so the agent can see what it built."""

import frappe

from builder.ai.agent.artifact import WEB_TOOLS
from builder.ai.agent.registry import allowed_tool_names
from builder.ai.agent.tools.preview import (
	COLOR_SCHEMES,
	VIEWPORTS,
	capture_with_contrast,
	contrast_note,
	page_error,
	tile_screenshot,
)
from builder.mcp.tools.base import Result, Tool, ToolError, page_for, page_label
from builder.mcp.tools.pages import PAGE

logger = frappe.logger("builder.mcp.tools")


def preview_page(page: str, viewport: str = "desktop", color_scheme: str = "light") -> Result:
	page_id = page_for(page)
	doc = frappe.get_doc("Builder Page", page_id)
	try:
		html = doc.get_preview_html(color_scheme=color_scheme)
	except Exception as error:
		raise ToolError(page_error(doc, error)) from None
	try:
		image, unreadable = capture_with_contrast(html, viewport, block_external=not may_reach_web())
	except Exception:
		logger.warning("preview_page: render failed for %s", page_id, exc_info=True)
		raise ToolError("The screenshot renderer isn't available right now. Carry on without it.") from None
	tiles, complete = tile_screenshot(image)
	text = f"Page {page_label(page_id)} as {len(tiles)} screenshot(s), {viewport}, {color_scheme} mode, top to bottom."
	if not complete:
		text += " They stop before the end of the page: you haven't seen the rest."
	return Result(text + contrast_note(unreadable), tiles)


def may_reach_web() -> bool:
	"""As Bob's runs (artifact.may_reach_web): not once a hosting app withheld a web tool, in which case the
	server's Chromium loads nothing from outside and the screenshot shows what the site's visitors get."""
	allowed = allowed_tool_names()
	return allowed is None or WEB_TOOLS <= allowed


TOOLS = [
	Tool(
		name="preview_page",
		title="Preview a page",
		description=(
			"Screenshots of a page's draft, top to bottom, plus any text that is unreadable in light or dark "
			"mode. Preview after writing a page or a big edit, and fix what looks broken."
		),
		properties={
			"page": PAGE,
			"viewport": {"type": "string", "enum": list(VIEWPORTS), "description": "Default desktop."},
			"color_scheme": {"type": "string", "enum": list(COLOR_SCHEMES), "description": "Default light."},
		},
		required=("page",),
		handler=preview_page,
		read_only=True,
	),
]
