"""Settings & theme tools.

Page-level settings (SEO/meta/lang/custom HTML) and theme variables are safe and
reversible, so they are `side="server"` and apply immediately. Site-wide settings
(global script/style/head/body HTML) and the home page affect every visitor and
are hard to undo, so they are `side="terminal"` and go through the confirm-gate
(builder/ai/agent/pending.py); the user approves before they apply. Publishing
applies immediately too: Bob publishes only when the user asks, and that ask is
the approval.
"""

import re
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import frappe

from builder.ai.agent import pending
from builder.ai.agent.page_changes import page_row
from builder.ai.agent.pending import ASKS_FIRST, PendingAction
from builder.ai.agent.registry import Tool
from builder.ai.agent.tools.query import resolve_page_reference
from builder.ai.public_files import publish_attachments
from builder.ai.stock_look import unseen_creams

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext

PAGE_SETTING_FIELDS = {
	"page_title",
	"meta_description",
	"meta_image",
	"canonical_url",
	"language",
	"head_html",
	"body_html",
	"disable_indexing",
}


# --- page + theme (server, auto) ----------------------------------------


def set_page_settings(ctx: "ToolContext", args: dict) -> str:
	page_id, why = settings_page(ctx, args)
	if not page_id:
		return why
	updates = {f: args[f] for f in PAGE_SETTING_FIELDS if f in args and args[f] is not None}
	if args.get("route"):
		route = args["route"].strip().strip("/")
		if taken := route_taken(page_id, route):
			return (
				f"FAILED: route '/{route}' is already used by page {taken} — read the site's "
				"routes (query_records 'Builder Page') and fit this page into the hierarchy "
				"instead of overwriting one."
			)
		updates["route"] = route
	if not updates:
		return "No recognised settings to update."
	if page_id != ctx.workspace.page_id:
		return hold_page_fields(ctx, page_id, updates)
	note = save_page_settings(page_id, updates)
	emit_refetch(ctx, "page")
	return f"Updated page settings: {', '.join(updates)}.{note}"


def settings_page(ctx: "ToolContext", args: dict) -> tuple[str | None, str]:
	"""The page a settings or data script tool changes: the working page, or another page it names.
	A named page the turn has open becomes the working page, so it changes now, not on the card."""
	if not (ref := str(args.get("page") or "").strip()):
		return ctx.workspace.page_id, "" if ctx.workspace.page_id else "No page in context."
	page_id, why = resolve_page_reference(ref)
	if page := ctx.workspace.pages.get(page_id):
		ctx.workspace.page = page
	return page_id, "" if page_id else f"FAILED: {why}. Nothing was changed."


def hold_page_fields(ctx: "ToolContext", page_id: str, updates: dict) -> str:
	"""Another page's settings or data script, already checked, held for the user's OK on the turn's card."""
	content, changes = ctx.workspace.page_changes.set_fields(page_id, updates)
	ctx.workspace.hold_back_cards(ctx)
	ctx.events.set_done_summary(f"Prepared for {page_row(page_id)['title']}: {'; '.join(changes)}")
	return content


def route_taken(page_id: str, route: str) -> str | None:
	return frappe.db.get_value("Builder Page", {"route": route, "name": ("!=", page_id)})


def save_page_settings(page_id: str, updates: dict) -> str:
	"""Write settings to a page. Returns a note on a dynamic route."""
	# guests fetch the meta image, and a favicon or og:image in head_html
	publish_attachments(updates)
	if "route" in updates:
		# A route change must run the doc lifecycle (dynamic-route detection,
		# website cache clear) or the new URL won't resolve until a manual clear.
		doc = frappe.get_doc("Builder Page", page_id)
		doc.update(updates)
		doc.save()
		return dynamic_route_note(doc)
	frappe.db.set_value("Builder Page", page_id, updates)
	return ""


def dynamic_route_note(doc) -> str:
	"""Teach the param mechanism at the moment it becomes relevant — the follow-up
	data script is written blind otherwise."""
	if not doc.dynamic_route:
		return ""
	params = [a or b for a, b in re.findall(r"<(\w+)>|:(\w+)", doc.route)]
	if not params:
		return ""
	return (
		f" The route is DYNAMIC — {', '.join(params)} arrive(s) in the page data script as "
		f"frappe.form_dict.{params[0]}; load the record from it there (write_page_data_script) "
		"and bind the blocks to the keys you set."
	)


def emit_refetch(ctx: "ToolContext", *resources: str) -> None:
	"""Tell any open editor to refetch state this tool changed OUTSIDE the block
	ops it mirrors (theme variables, evaluated page data, page doc fields) — the
	canvas loads these once at editor start and would otherwise show stale state
	until a manual refresh."""
	# None when a card's Apply runs the tool, with no turn
	if not (events := getattr(ctx, "events", None)):
		return
	# after_commit: the client re-READS these rows, so the emit must not outrun
	# the round's commit (AgentRunner.checkpoint).
	if "variables" in resources:
		# the site's tokens: every chat panel of the user reloads them
		events.emit("refetch", resources=["variables"], after_commit=True)
	if page_resources := [resource for resource in resources if resource != "variables"]:
		ctx.workspace.emit_to_canvas(ctx, "refetch", resources=page_resources, after_commit=True)


def clean_variable_id(raw: str) -> str:
	"""A Builder Token's doc name doubles as its CSS custom-property name, so it
	must be a valid css ident: lowercase, [a-z0-9_-] only."""
	return re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-")


STOCK_GROUND = (
	"FAILED: {value} is a warm near-white, the ground of the stock generated look under any "
	"name (cream, paper, chalk, sunwashed). Unless the user asked for it or their brand already "
	"uses it, pick pure white, near-black or a colour you'd name, and set the token again. If "
	"they did, set this same value again and it is saved."
)


def set_design_token(ctx: "ToolContext", args: dict) -> str:
	"""Create or update a site theme token (Builder Token). The CSS handle is
	var(--<doc name>); token_name is only the human label. An explicit `id`
	becomes the doc name, so the caller knows the handle before creating it. The
	result names the exact handle so the model references something that resolves."""
	label = (args.get("token_name") or "").strip().lstrip("-")
	value = (args.get("value") or "").strip()
	if not label or not value:
		return "token_name and value are required."
	requested_type = (args.get("type") or "").strip()
	if requested_type == "Dimension":
		# Coercing to Color would quietly file '96px' in the palette.
		return (
			"FAILED: spacing, sizes and radii are not tokens. Set the value literally on the "
			"block instead (padding: '96px 24px'). Only Color and Font are tokens."
		)
	token_type = requested_type if requested_type in ("Color", "Font") else "Color"
	if token_type == "Font":
		# A Font token's value is a bare family name — a stack or var() here would
		# break resolution at every font-loading site.
		value = value.split(",")[0].strip().strip("'\"")
		if not value or value.startswith("var("):
			return "FAILED: a Font token's value must be a bare font family name, e.g. 'Fraunces'."
	if token_type == "Color" and unseen_creams(ctx, [value]):
		return STOCK_GROUND.format(value=value)
	fields = {
		"type": token_type,
		"value": value,
		"dark_value": (args.get("dark_value") or "").strip() if token_type == "Color" else "",
	}
	wanted_id = clean_variable_id(args.get("id") or "")
	# The model may pass the label OR the id/handle it saw in query_records.
	existing = (
		(wanted_id and frappe.db.exists("Builder Token", wanted_id))
		or frappe.db.exists("Builder Token", label)
		or frappe.db.exists("Builder Token", {"token_name": label})
	)
	if existing:
		doc = frappe.get_doc("Builder Token", existing)
		doc.update(fields)
		# Full save (not db.set_value) so on_update busts the rendered-CSS cache.
		doc.save(ignore_permissions=True)
		emit_refetch(ctx, "variables")
		return f"Updated theme variable '{doc.token_name}' — reference it in styles as var(--{doc.name})."
	doc = frappe.get_doc(
		{"doctype": "Builder Token", "token_name": label, "group": "Brand", **fields}
		# set_name survives naming (insert clears doc.name before autoname runs),
		# so the caller can know the var(--<id>) handle before the doc exists.
	).insert(ignore_permissions=True, set_name=wanted_id or None)
	emit_refetch(ctx, "variables")
	return (
		f"Created theme variable '{label}'. Reference it in styles EXACTLY as var(--{doc.name}) — "
		f"'{label}' is only the display label, so var(--{label}) will NOT resolve."
	)


# --- sensitive (terminal, confirm-gated) --------------------------------


def request_set_home_page(ctx: "ToolContext", args: dict) -> PendingAction:
	route = (args.get("route") or "").strip()
	return PendingAction(f"Set the site home page to '{route}'?", {"route": route}, confirm="Set home page")


def publish_pages(ctx: "ToolContext", args: dict) -> str:
	staged = getattr(ctx.workspace, "page_changes", None)
	held = {edit.page["page_id"] for edit in staged.staged()} if staged else set()
	results = [publish_one(ref, held) for ref in args.get("pages") or [ctx.workspace.page_id or ""]]
	if any(page_id == ctx.workspace.page_id for page_id, _ in results):
		emit_refetch(ctx, "page")
	return "\n".join(line for _, line in results)


def publish_one(ref: str, held: set[str]) -> tuple[str | None, str]:
	"""Publish one page as the editor's Publish button does. Returns the page id when
	it went live, and a result line for the model."""
	page_id, why = resolve_page_reference(ref)
	if not page_id:
		return None, f"FAILED: {why}."
	if shared := pages_sharing(ref, page_id):
		return None, f"NOT PUBLISHED: '{ref}' names more than one page ({shared}). Pass the page id."
	page = page_row(page_id)
	name = f"{page['title']} ({page['route']})"
	if page_id in held:
		return None, (
			f"NOT PUBLISHED: {name} has changes waiting on the card at the end of this turn. "
			"Tell the user to publish it once they apply them."
		)
	doc = frappe.get_doc("Builder Page", page_id)
	if not doc.has_permission("write"):
		return None, f"FAILED: this user can't publish {name}."
	if doc.published and not doc.draft_blocks:
		return None, f"ALREADY LIVE: {name} has no unpublished changes."
	doc.publish()
	return page_id, f"Published {name}."


def pages_sharing(ref: str, page_id: str) -> str:
	"""The pages a route or title names when it names several. A read can take the live
	one; a publish can't guess, since a draft redesign often shares its route."""
	if ref == page_id:
		return ""
	path = urlparse(ref).path if "://" in ref else ref
	bare = path.strip().strip("/")
	rows = frappe.get_all(
		"Builder Page",
		or_filters={"route": ["in", (bare, f"/{bare}")], "page_title": ref.strip()},
		fields=["name", "page_title", "published"],
	)
	if len(rows) < 2:
		return ""
	return ", ".join(f"{r.name}: {r.page_title}, {'live' if r.published else 'draft'}" for r in rows)


def request_edit_global_settings(ctx: "ToolContext", args: dict) -> PendingAction:
	payload = {f: args[f] for f in pending.GLOBAL_SETTING_FIELDS if f in args and args[f] is not None}
	summary = f"Update site-wide settings ({', '.join(payload) or 'none'})? These load on EVERY page."
	return PendingAction(summary, payload, confirm="Update")


set_page_settings_tool = Tool(
	name="set_page_settings",
	on_page=True,
	label=("Updating page settings", "Updated page settings"),
	side="server",
	description=(
		"Update a page's SEO/meta and page-level settings (title, URL route, meta description, meta image, "
		"canonical URL, language, custom head/body HTML, disable indexing). The open page's apply "
		"immediately; another page's (`page`) wait for the user's OK on a card when your turn ends."
	),
	mcp_description=(
		"Change a page's SEO, meta and page-level settings: title, URL route, meta description, meta "
		"image, canonical URL, language, custom head and body HTML, and indexing. They are live at once."
	),
	parameters={
		"type": "object",
		"properties": {
			"page": {
				"type": "string",
				"description": "Another page of this site (id, route or title). Leave out for the open page.",
			},
			"page_title": {
				"type": "string",
				"description": (
					"A page that shows one record per URL (a collection's post page, a route with "
					"params) titles each from its data script: data.title = the record's title."
				),
			},
			"route": {
				"type": "string",
				"description": (
					"The page's URL path, e.g. 'bakery' or 'menu/drinks' (no leading slash needed). "
					"A DYNAMIC route takes params in angle brackets — 'partners/<partner_id>' serves "
					"/partners/acme with frappe.form_dict.partner_id = 'acme' available to the page "
					"data script. Fit new routes into the site's existing hierarchy."
				),
			},
			"meta_description": {"type": "string"},
			"meta_image": {"type": "string"},
			"canonical_url": {"type": "string"},
			"language": {"type": "string"},
			"head_html": {"type": "string"},
			"body_html": {"type": "string"},
			"disable_indexing": {"type": "boolean"},
		},
		"required": [],
	},
	handler=set_page_settings,
)


def describe_set_design_token(ctx, args: dict) -> tuple[str, str]:
	# The argument is token_name: reading `name` made every token read "Set theme variable".
	if token := args.get("token_name") or args.get("id"):
		return f"Setting token: {token}", f"Set token: {token}"
	return "Setting a theme variable", "Set theme variable"


set_design_token_tool = Tool(
	name="set_design_token",
	describe=describe_set_design_token,
	side="server",
	description=(
		"Create or update a design token (Builder Token) — the site's design system. "
		"Colors and font families restyle the whole site from one place. The result "
		"names the exact CSS handle to use in styles — var(--<id>). Pass an explicit "
		"`id` (e.g. 'acme-ink', 'acme-font-heading') to CHOOSE that handle upfront, so "
		"you can write var(--acme-ink) in briefs and styles you compose in the same "
		"turn. type is Color or Font (value = bare family name); give a dark_value for "
		"colours. Spacing, sizes and radii are NOT tokens — set them as literal values "
		"on the block."
	),
	mcp_description=(
		"Create or update a design token (Builder Token): the site's colors and font families, which "
		"restyle the whole site from one place. The result names the CSS handle to use in styles: "
		"var(--<id>). Give an `id` (such as 'acme-ink') to choose the handle before you write the styles "
		"that use it. type is Color or Font (value is the bare family name). Give colors a dark_value. "
		"Spacing, sizes and radii are not tokens: set them as values on the block."
	),
	parameters={
		"type": "object",
		"properties": {
			"token_name": {
				"type": "string",
				"description": "Human label, e.g. Brand Primary.",
			},
			"id": {
				"type": "string",
				"description": (
					"Optional explicit handle id: lowercase letters/digits/hyphens, unique and "
					"brand-prefixed (e.g. 'acme-ink'). Becomes the <id> in var(--<id>). Omit to "
					"get a generated uuid handle."
				),
			},
			"value": {"type": "string"},
			"dark_value": {"type": "string"},
			"type": {"type": "string", "enum": ["Color", "Font"]},
		},
		"required": ["token_name", "value"],
	},
	handler=set_design_token,
)

set_home_page_tool = Tool(
	name="set_home_page",
	label=("Setting the home page", "Set the home page"),
	side="terminal",
	description="Propose making a route the site's home page (served at /). SENSITIVE — ends your turn and asks the user to confirm before changing the global setting.",
	mcp_description=("Make a route the site's home page, served at /. " + ASKS_FIRST),
	parameters={
		"type": "object",
		"properties": {"route": {"type": "string"}},
		"required": ["route"],
	},
	handler=pending.apply_home_page,
	needs_approval=request_set_home_page,
)


def describe_publish_page(ctx, args: dict) -> tuple[str, str]:
	count = len(args.get("pages") or [])
	what = f"{count} pages" if count > 1 else "the page"
	return f"Publishing {what}", f"Published {what}"


publish_page_tool = Tool(
	name="publish_page",
	on_page=True,
	describe=describe_publish_page,
	side="server",
	description=(
		"Publish pages, as the editor's Publish button does: each page's current draft goes live at its "
		"route for every visitor. Only when the user asks to publish or go live, never on your own "
		"after a build. Pages they name (this page, the pricing page) need no confirmation: their ask "
		"is the approval. A broad ask ('publish everything', 'all pages') is a scope to check, not a "
		"list, since a sweep also catches drafts nobody meant to ship. First find what it would change "
		"(run_python: Builder Pages, not templates, that are unpublished or whose draft_blocks differs "
		"from blocks, with their name, route and project_folder; a draft identical to the live blocks "
		"is no change). If that's a few pages they'd expect, publish them. If it's many, or spread "
		"across folders, ask one quick present_ui question first: say how many, quoting counts the "
		"snippet returns per folder (never count a list yourself), offer the scopes that fit (the open "
		"page's folder, everything with changes, let me pick), then publish what they choose. Tool "
		"results don't carry into your next turn, so a card that lists pages keeps their ids in a note "
		"(never on the card, ids mean nothing to the user) to map the reply back. Defaults to the open "
		"page."
	),
	mcp_description=(
		"Put a page's draft live, as the editor's Publish button does. Visitors see it at once. Only when"
		" the user asks for it."
	),
	parameters={
		"type": "object",
		"properties": {
			"pages": {
				"type": "array",
				"items": {"type": "string"},
				"description": (
					"Page ids to publish. A route, title or URL also resolves when no other page "
					"shares it. Omit for the open page."
				),
			}
		},
		"required": [],
	},
	handler=publish_pages,
)

edit_global_settings_tool = Tool(
	name="edit_global_settings",
	label=("Updating site settings", "Updated site settings"),
	side="terminal",
	description="Propose site-wide code that loads on EVERY page: global script (JS), style (CSS), head_html, body_html. SENSITIVE — ends your turn and asks the user to confirm before applying.",
	mcp_description=(
		"Change the site-wide code that loads on every page: global script (JS), style (CSS), head_html "
		"and body_html. " + ASKS_FIRST
	),
	parameters={
		"type": "object",
		"properties": {
			"script": {"type": "string"},
			"style": {"type": "string"},
			"head_html": {"type": "string"},
			"body_html": {"type": "string"},
		},
		"required": [],
	},
	handler=pending.apply_global_settings,
	needs_approval=request_edit_global_settings,
)

TOOLS = [
	set_page_settings_tool,
	set_design_token_tool,
	set_home_page_tool,
	publish_page_tool,
	edit_global_settings_tool,
]
