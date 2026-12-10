"""Finding, reading, creating and publishing pages."""

import frappe

from builder.ai import markup as page_markup
from builder.ai.agent.page_changes import create_page as insert_page
from builder.ai.agent.selectors import design_digest, find_block
from builder.ai.agent.tools.query import render_components, render_reference, render_scripts
from builder.ai.agent.tools.settings import publish_one
from builder.ai.page_writer import load_page_root
from builder.mcp.tools.base import Result, Tool, ToolError, page_for, page_label

MAX_PAGES = 200
# a read's style sets, kept for the edits that use them by name in later calls
SETS_KEY = "builder_mcp_sets:{user}:{page}"
SETS_SECONDS = 2 * 60 * 60
SET_PREFIX = "s"
# Long enough to cover an agent previewing and thinking between two writes.
HOLD_SECONDS = 90


def list_pages() -> Result:
	pages = frappe.get_list(
		"Builder Page",
		filters={"is_template": 0},
		fields=["name", "page_title", "route", "published", "dynamic_route"],
		order_by="modified desc",
		limit=MAX_PAGES,
	)
	if not pages:
		return Result("This site has no pages yet. create_page makes one.")
	drafts = set(
		frappe.get_all(
			"Builder Page",
			filters={"name": ("in", [p.name for p in pages]), "draft_blocks": ("is", "set")},
			pluck="name",
		)
	)
	home = (frappe.db.get_single_value("Builder Settings", "home_page") or "").strip("/")
	lines = [page_line(page, page.name in drafts, home) for page in pages]
	more = " (the most recently changed ones)" if len(pages) == MAX_PAGES else ""
	count = f"{len(pages)} page" + ("" if len(pages) == 1 else "s")
	return Result(f"{count}{more}, last changed first. Name a page by its id or route.\n" + "\n".join(lines))


def page_line(page, has_draft: bool, home: str) -> str:
	route = (page.route or "").strip("/")
	notes = ["live" if page.published else "not published"]
	if page.published and has_draft:
		notes.append("unpublished changes")
	if page.dynamic_route:
		notes.append("dynamic route")
	if home and route == home:
		notes.append("home page")
	return f"- {page.name} '{page.page_title or page.name}' /{route} ({', '.join(notes)})"


def read_page(page: str, block: str | None = None) -> Result:
	page_id = page_for(page)
	label = page_label(page_id)
	root = load_page_root(page_id)
	if root is None:
		return Result(f"Page {label} has no blocks yet. Build it with write_page.")
	refs = page_markup.short_refs(root)
	if block:
		return Result(read_block(root, block, refs, label))
	sets = {}
	parts = (
		f"Page {label}, as it is in the editor (its draft, when it has one). Change it with edit_page and "
		"these @refs; get_guide('markup') explains the edit script.",
		render_reference(root, design_digest(root), SET_PREFIX, sets, refs),
		render_components(root),
		render_scripts(page_id),
	)
	remember_sets(page_id, sets)
	return Result("\n\n".join(part for part in parts if part))


def read_block(root: dict, ref: str, refs: dict, label: str) -> str:
	found = find_block(root, ref)
	if found is None:
		raise ToolError(f"Page {label} has no block {ref}. read_page without `block` shows its @refs.")
	subtree = page_markup.dump_block(found, refs=refs, set_prefix=None)
	return f"Block @{refs.get(found['blockId'])} of page {label}, with everything inside it:\n{subtree}"


def remember_sets(page_id: str, sets: dict) -> None:
	frappe.cache.set_value(sets_key(page_id), sets, expires_in_sec=SETS_SECONDS)


def remembered_sets(page_id: str) -> dict:
	return frappe.cache.get_value(sets_key(page_id)) or {}


def sets_key(page_id: str) -> str:
	return SETS_KEY.format(user=frappe.session.user, page=page_id)


def create_page(title: str, route: str, markup: str | None = None) -> Result:
	created = insert_page({"title": title.strip(), "route": route, "folder": ""})
	if created["status"] != "created":
		raise ToolError(f"Couldn't create the page: {created['detail']}.")
	text = f"Created page {page_label(created['page_id'])}."
	if not markup:
		return Result(f"{text} It is empty: build it with write_page.")
	from builder.mcp.tools.writes import write_page

	return Result(f"{text}\n{write_page(created['page_id'], markup).text}")


def publish_page(page: str) -> Result:
	page_id, line = publish_one(page, held=set(), own_locks=set())
	if page_id is None and not line.startswith("ALREADY LIVE"):
		raise ToolError(line.removeprefix("FAILED: "))
	if page_id:
		hold_open_editors(page_id, 0)
		refetch_in_open_editors(page_id)
	return Result(line)


def refetch_in_open_editors(page_id: str) -> None:
	"""An editor with the page open reloads its doc, as after Bob's publish, so it shows the page live."""
	from builder.ai.agent.events import EVENT_PREFIX

	frappe.publish_realtime(
		f"{EVENT_PREFIX}_refetch_{page_id}",
		{"page_id": page_id, "resources": ["page"]},
		user=frappe.session.user,
		after_commit=True,
	)


def hold_open_editors(page_id: str, seconds: int = HOLD_SECONDS) -> None:
	"""An editor with the page open goes read-only for `seconds` (0 ends it), so neither its user nor Bob changes the
	page between an agent's writes. Each write renews it and a publish ends it. Only the editor waits: an agent's calls
	are never refused or slowed by it."""
	from builder.ai.agent.events import EVENT_PREFIX

	frappe.publish_realtime(
		f"{EVENT_PREFIX}_agent_{page_id}",
		{"page_id": page_id, "seconds": seconds},
		user=frappe.session.user,
		after_commit=True,
	)


PAGE = {
	"type": "string",
	"description": "The page's id (from list_pages), its route, or its title.",
}

TOOLS = (
	Tool(
		name="list_pages",
		title="List pages",
		description="The site's pages: id, title, route, and whether each is live or has unpublished changes.",
		properties={},
		handler=list_pages,
		read_only=True,
	),
	Tool(
		name="read_page",
		title="Read a page",
		description=(
			"A page as page markup: every block with its @ref, styles and text, the page's design digest "
			"(fonts, colours, spacing), the components it embeds and its scripts. Read before you edit, and "
			"read the site's other pages (the home page first) to match their design. A very large page comes "
			"as an outline; `block` then shows one block's subtree with its styles."
		),
		properties={
			"page": PAGE,
			"block": {
				"type": "string",
				"description": "One block's @ref, to read just that block and its children.",
			},
		},
		required=("page",),
		handler=read_page,
		read_only=True,
	),
	Tool(
		name="create_page",
		title="Create a page",
		description=(
			"Create a new, unpublished page. Pass `markup` to build it in the same call (as write_page). "
			"list_pages first, so the route fits the site and isn't taken."
		),
		properties={
			"title": {"type": "string", "description": "The page title, e.g. 'Careers'."},
			"route": {"type": "string", "description": "A free URL path, e.g. 'careers' or 'menu/drinks'."},
			"markup": {"type": "string", "description": "Optional: the whole page as page markup."},
		},
		required=("title", "route"),
		handler=create_page,
	),
	Tool(
		name="publish_page",
		title="Publish a page",
		description=(
			"Put a page's draft live, as the editor's Publish button does. Visitors see it at once. Publish "
			"only when the user asks you to."
		),
		properties={"page": PAGE},
		required=("page",),
		handler=publish_page,
	),
)
