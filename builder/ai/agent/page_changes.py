"""Changes Bob proposes for pages the turn has not opened.

Changes to an open page apply live (page/working_page.py). New pages, and the settings and data
script of a page the turn has not opened, wait for the end of the turn, where they go to the user
as one confirm card (apply_page_changes).
"""

import frappe

from builder.ai import auto_publish, locks

# Change lines a page shows on the card before the rest fold into "+N more".
MAX_CHANGE_LINES = 6
MAX_NEW_PAGES = 5
APPLY_LOCK_TTL = 60

# How the card names a page setting it changes, past the title, route and indexing lines.
FIELD_NAMES = {
	"meta_description": "meta description",
	"meta_image": "share image",
	"canonical_url": "canonical URL",
	"language": "language",
	"head_html": "head HTML",
	"body_html": "body HTML",
	"page_data_script": "data script",
}


def page_row(page_id: str) -> dict:
	row = frappe.db.get_value("Builder Page", page_id, ["page_title", "route"], as_dict=True) or {}
	return {
		"page_id": page_id,
		"title": row.get("page_title") or page_id,
		"route": route_path(row.get("route")),
	}


def route_path(route: str | None) -> str:
	return "/" + (route or "").strip().strip("/")


def describe_field(field: str, value) -> str:
	if field == "page_title":
		return f"Set the title to “{value}”"
	if field == "route":
		return f"Move it to /{value}"
	if field == "disable_indexing":
		return "Hide it from search engines" if value else "Let search engines index it"
	return f"Set the {FIELD_NAMES.get(field, field)}"


def summarise(lines: list[str]) -> list[str]:
	if len(lines) <= MAX_CHANGE_LINES:
		return lines
	rest = len(lines) - MAX_CHANGE_LINES + 1
	return [*lines[: MAX_CHANGE_LINES - 1], f"+{rest} more changes"]


class OtherPageEdit:
	"""The settings and data script a page the turn has not opened is to get, which apply as they are."""

	def __init__(self, page_id: str):
		self.page = page_row(page_id)
		self.fields: dict = {}

	@property
	def changes(self) -> list[str]:
		# a field set twice keeps its last line
		return [describe_field(field, value) for field, value in self.fields.items()]

	@property
	def staged(self) -> bool:
		return bool(self.fields)

	def set_fields(self, updates: dict) -> list[str]:
		self.fields.update(updates)
		return [describe_field(field, value) for field, value in updates.items()]

	def payload(self) -> dict:
		return {
			**self.page,
			"changes": summarise(self.changes),
			"change_count": len(self.changes),
			"fields": self.fields,
		}


class PageChanges:
	"""Everything a turn proposes outside its open pages."""

	def __init__(self, folder: str | None = None):
		self.edits: dict[str, OtherPageEdit] = {}
		self.new_pages: list[dict] = []
		self.folder = folder or ""

	def __bool__(self) -> bool:
		return bool(self.new_pages or self.staged())

	def set_fields(self, page_id: str, updates: dict) -> tuple[str, list[str]]:
		"""Settings or a data script for another page, checked by the tool that sets them."""
		edit = self.edits.get(page_id) or OtherPageEdit(page_id)
		self.edits[page_id] = edit
		changes = edit.set_fields(updates)
		return (
			f"Prepared: {'; '.join(changes)}.\nNOT APPLIED YET: this change to '{edit.page['title']}' "
			f"({edit.page['route']}) waits for the user's OK, which they give on a card shown when your "
			"turn ends. Your reply says what you prepared for which page and that it applies once they "
			"confirm, never that it's done.",
			changes,
		)

	def propose_page(self, title: str, route: str, brief: str) -> str:
		title, brief = (title or "").strip(), (brief or "").strip()
		route = (route or "").strip().strip("/. ")
		if not title or not route:
			return "FAILED: a new page needs a title and a route."
		if len(self.new_pages) >= MAX_NEW_PAGES:
			return (
				f"FAILED: at most {MAX_NEW_PAGES} new pages per turn; propose the rest after these are built."
			)
		if taken := route_owner(route) or next((p for p in self.new_pages if p["route"] == route), None):
			owner = taken if isinstance(taken, str) else "another page you proposed"
			return f"FAILED: /{route} is already used by {owner}. Read the site's routes and pick a free one."
		self.new_pages.append({"title": title, "route": route, "brief": brief, "folder": self.folder})
		return (
			f"PROPOSED, NOT CREATED: '{title}' at /{route}. The user confirms it on a card when your turn "
			"ends; once they do, it is created and you build it in the next turn from this brief, so "
			"don't build it now and don't use generate_page for it. Your reply says what page you "
			"propose and that you'll build it once they confirm."
		)

	def payload(self) -> dict:
		return {
			"pages": [edit.payload() for edit in self.staged()],
			"new_pages": self.new_pages,
		}

	def reply(self) -> str:
		"""The turn's reply when the model wrote none."""
		names = [f"“{p['title']}”" for p in self.new_pages] + [f"“{e.page['title']}”" for e in self.staged()]
		return f"I've prepared changes to {', '.join(names)}. Check them below and apply when you're happy."

	def card_text(self) -> str:
		"""The card as text: what the model sees of it on later turns."""
		lines = ["Waiting for the user's OK:"]
		lines += [f"- New page “{p['title']}” at /{p['route']}. Brief: {p['brief']}" for p in self.new_pages]
		lines += [f"- “{e.page['title']}” ({e.page['route']}): {'; '.join(e.changes)}" for e in self.staged()]
		return "\n".join(lines)

	def staged(self) -> list[OtherPageEdit]:
		return [edit for edit in self.edits.values() if edit.staged]

	def dropped_note(self) -> str:
		if not self:
			return ""
		names = [f"“{p['title']}”" for p in self.new_pages] + [f"“{e.page['title']}”" for e in self.staged()]
		return f" The changes I prepared for {', '.join(names)} were not applied."


def route_owner(route: str) -> str | None:
	"""The title of the page serving `route`, if any."""
	bare = route.strip("/")
	row = frappe.db.get_value(
		"Builder Page", {"route": ("in", (bare, f"/{bare}"))}, ["page_title", "name"], as_dict=True
	)
	return (row.page_title or row.name) if row else None


def apply_page_changes(payload: dict, skip: list | None = None) -> tuple[str, list[dict]]:
	"""Apply a confirmed card: new pages first (an edit may link to one), then each
	page's edits. Every page succeeds or fails on its own, and a page the user unticked
	(its key in `skip`) is left as it is. Returns the outcome line and one result per
	page for the card to show."""
	skip = set(skip or [])
	items = [(create_page, item, "create") for item in payload.get("new_pages") or []]
	items += [(apply_page_edit, item, "edit") for item in payload.get("pages") or []]
	results = [
		left_out(item, action) if card_key(item) in skip else isolated(apply, item, action)
		for apply, item, action in items
	]
	return outcome_text(results), results


def card_key(item: dict) -> str:
	"""How the card names a row: the page, or for a page not created yet, its route."""
	return item.get("page_id") or f"new:{route_path(item.get('route'))}"


def left_out(item: dict, action: str) -> dict:
	return {**result_row(item, action), "status": "skipped"}


def result_row(item: dict, action: str) -> dict:
	return {
		"action": action,
		"page_id": item.get("page_id"),
		"title": item.get("title"),
		"route": route_path(item.get("route")),
	}


def isolated(apply, item: dict, action: str) -> dict:
	"""One page's share of the card: a crash rolls back only that page and reads
	as its failure."""
	result = result_row(item, action)
	frappe.db.savepoint("page_change")
	try:
		return {**result, **apply(item)}
	except Exception as e:
		frappe.db.rollback(save_point="page_change")
		return {**result, "status": "failed", "detail": failure_reason(e, action)}


def failure_reason(e: Exception, action: str) -> str:
	if isinstance(e, frappe.PermissionError):
		return "you aren't permitted to create pages" if action == "create" else "you can't edit it"
	if isinstance(e, frappe.ValidationError):
		return str(e) or "the page didn't validate"
	frappe.log_error(f"Bob couldn't {action} a page", "builder.ai.page_changes")
	return "something went wrong"


def create_page(item: dict) -> dict:
	route = (item.get("route") or "").strip().strip("/")
	if owner := route_owner(route):
		return {"status": "failed", "detail": f"/{route} was taken meanwhile by {owner}"}
	doc = frappe.get_doc(
		{
			"doctype": "Builder Page",
			"page_title": item.get("title"),
			"route": route,
			"project_folder": item.get("folder") or "",
			"published": 0,
		}
	).insert()
	return {"page_id": doc.name, "status": "created", "brief": item.get("brief") or ""}


def apply_page_edit(item: dict) -> dict:
	from builder.ai.agent.tools.settings import route_taken, save_page_settings
	from builder.ai.snapshots import save_revert_snapshot
	from builder.builder.page_versions import get_page_state

	page_id, fields = item.get("page_id") or "", dict(item.get("fields") or {})
	if item.get("ops"):
		return {"status": "failed", "detail": "block edits held on a card no longer apply. Ask me again"}
	if not frappe.db.exists("Builder Page", page_id):
		return {"status": "failed", "detail": "the page was deleted"}
	if not frappe.has_permission("Builder Page", "write", doc=page_id):
		raise frappe.PermissionError
	with locks.guard(locks.page_key(page_id), APPLY_LOCK_TTL) as token:
		if not token:
			return {"status": "failed", "detail": "another AI task is editing it right now"}
		if (route := fields.get("route")) and (owner := route_taken(page_id, route)):
			return {"status": "failed", "detail": f"/{route} was taken meanwhile by {owner}"}
		if state := get_page_state(page_id):
			save_revert_snapshot(page_id, state)
		save_page_settings(page_id, fields)
		# the user's OK is the end of this edit, so auto-publish puts it out now
		published, error = auto_publish.try_publish(page_id) if auto_publish.is_on() else (None, "")
	refetch_open_editors(page_id)
	result = {"status": "changed", "detail": "; ".join(item.get("changes") or [])}
	if published:
		result["published"] = published
	elif error:
		result["publish_failed"] = error
	return result


def refetch_open_editors(page_id: str) -> None:
	"""An editor with this page open reloads the settings and data the card changed."""
	from builder.ai.agent.events import EVENT_PREFIX
	from builder.ai.session import page_home

	frappe.publish_realtime(
		f"{EVENT_PREFIX}_refetch_{page_home(page_id)}",
		{"page_id": page_id, "resources": ["page", "page_data"]},
		user=frappe.session.user,
		after_commit=True,
	)


def outcome_text(results: list[dict]) -> str:
	lines = []
	for r in results:
		name = f"“{r['title']}” ({r['route']})"
		if r["status"] == "failed":
			verb = "create" if r["action"] == "create" else "change"
			lines.append(f"Couldn't {verb} {name}, so nothing was changed there: {r['detail']}.")
		elif r["status"] == "skipped":
			lines.append(
				f"The user left out {name}, so it was not {'created' if r['action'] == 'create' else 'changed'}."
			)
		elif r.get("published"):
			lines.append(
				f"Changed {name} and put it {'on staging' if r['published'] == 'staging' else 'live'}."
			)
		elif r.get("publish_failed"):
			lines.append(
				f"Changed {name}, but publishing it failed ({r['publish_failed']}), so it's a draft."
			)
		else:
			lines.append(f"{'Created' if r['status'] == 'created' else 'Changed'} {name}.")
	return " ".join(lines) or "Nothing to apply."
