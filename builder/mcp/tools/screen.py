"""read_screen: what the user's Builder tab shows (builder.ai.screen), for an agent whose messages never pass
through Builder. Bob gets the same screen with each message."""

import frappe
from frappe.utils import pretty_date

from builder.ai.agent.page.context import PageContext, render_selection
from builder.ai.agent.registry import Tool
from builder.ai.agent.workspace import get_workspace_class
from builder.ai.page_writer import load_page_root
from builder.ai.screen import get_shared_screen
from builder.ai.session import page_of

NO_SCREEN = "No Builder tab of the user's sent its screen in the last two hours."


def run_read_screen(ctx, args: dict) -> str:
	shared = get_shared_screen()
	if not shared:
		return NO_SCREEN
	home, screen = shared["home"], shared["screen_context"]
	page_id = page_of(home)
	parts = [
		f"The user's Builder tab, {pretty_date(shared['at'])}: {get_place(home, page_id)}",
		get_selection(page_id, screen) if page_id else "",
		get_app_screen(home, screen),
	]
	return "\n\n".join(part for part in parts if part)


def get_place(home: str, page_id: str | None) -> str:
	if page_id:
		row = frappe.db.get_value("Builder Page", page_id, ["page_title", "route"], as_dict=True)
		if not row:
			return "the editor, on a page that was deleted since."
		if frappe.has_permission("Builder Page", "read", doc=page_id):
			return f"the editor, on the page '{row.page_title}' (route: {row.route}, id: {page_id})."
		return "the editor, on a page you cannot read."
	if home == "dashboard":
		return "the dashboard, with no page open."
	return f"the plugin view {home}."


def get_selection(page_id: str, screen: dict) -> str:
	selected = screen.get("selected_blocks") or []
	is_readable = frappe.db.exists("Builder Page", page_id) and frappe.has_permission(
		"Builder Page", "read", doc=page_id
	)
	if not selected or not is_readable:
		return ""
	if refs := render_selection(load_page_root(page_id), selected):
		return f"Selected on the canvas: {refs}. read_page this page for their markup."
	return ""


def get_app_screen(home: str, screen: dict) -> str:
	"""What the home's workspace tells Bob about the screen, such as the record open in an app's view."""
	try:
		workspace = get_workspace_class(home)(home, screen_context=screen)
	except frappe.ValidationError:
		frappe.clear_messages()
		return ""
	# read_page tells the page
	providers = [
		provider for provider in workspace.context_providers if not isinstance(provider, PageContext)
	]
	return "\n\n".join(text for provider in providers if (text := provider.text(None)))


read_screen = Tool(
	name="read_screen",
	side="server",
	reads_only=True,
	handler=run_read_screen,
	description=(
		"What the user's Builder tab shows: the page open in the editor and its selected blocks, or the record "
		"open in an app's view. Call it when the user means what they see, such as this page, this block or "
		"this entry."
	),
	parameters={"type": "object", "properties": {}, "required": []},
)
