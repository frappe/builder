import frappe
from pypika.functions import Concat

SESSION = "Builder AI Session"


def execute():
	"""A chat had a page. It now has a home, "page:<id>", and a chat with no page lives in
	the dashboard. Model sync keeps the old column. The list of other pages a chat was
	used on goes: every chat is listed everywhere."""
	# chats have no home any more: a site that never had one has nothing to move
	if not (frappe.db.has_column(SESSION, "page") and frappe.db.has_column(SESSION, "home")):
		return
	session = frappe.qb.DocType(SESSION)
	has_page = session.page.isnotnull() & (session.page != "")
	frappe.qb.update(session).set(session.home, Concat("page:", session.page)).where(has_page).run()
	frappe.qb.update(session).set(session.home, "dashboard").where(~has_page).run()
