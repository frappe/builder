"""Bob's finished edits going live without a Publish click: each user's own choice, off until
they turn it on."""

import frappe

PREFERENCE = "builder_ai_auto_publish"


def is_on(user: str | None = None) -> bool:
	# the user's own defaults: get_user_default would also look for a doctype named like the key
	return frappe.defaults.get_defaults_for(user or frappe.session.user).get(PREFERENCE) == "1"


def set_on(on: bool) -> None:
	if on:
		frappe.defaults.set_user_default(PREFERENCE, "1")
	else:
		frappe.defaults.clear_user_default(PREFERENCE)


def try_publish(page_id: str) -> tuple[str | None, str]:
	"""Publish an edit Bob finished, keeping the edit saved when publishing fails. Returns
	where it went ("live", "staging" or None), and why it failed."""
	frappe.db.savepoint("auto_publish")
	try:
		return publish_edit(page_id), ""
	except Exception as error:
		# a failed query aborts a Postgres transaction: nothing more saves until this rollback
		frappe.db.rollback(save_point="auto_publish")
		frappe.clear_messages()
		return None, str(error) or type(error).__name__


def publish_edit(page_id: str) -> str | None:
	"""Put an edit Bob finished where the page is. Returns "live" or "staging" when it
	published, None when there was nothing to put there."""
	doc = frappe.get_doc("Builder Page", page_id)
	where = destination(doc)
	if not where or not has_news(doc) or not doc.has_permission("write"):
		return None
	if where == "staging":
		doc.publish_to_staging()
	else:
		doc.publish()
	return where


def destination(doc) -> str | None:
	"""Where an edit to this page goes: staging or live as the page is, and live for a page
	never published. A page its owner took offline stays a draft."""
	if doc.staging:
		return "staging"
	if doc.published or not doc.published_at:
		return "live"
	return None


def has_news(doc) -> bool:
	# a page not yet served publishes its blocks; one already served, only a new draft
	if not (doc.published or doc.staging):
		return bool(doc.draft_blocks or doc.blocks)
	return bool(doc.draft_blocks)
