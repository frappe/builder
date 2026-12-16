"""What the user's Builder tab shows: its chat home, and the screen context of the view, such as the page and
its selected blocks in the editor. Bob's chat sends it with each message. The tab also sends it each time it
changes, for agents outside Builder, whose messages never pass through Builder. Both land here, so the copy
kept is the screen of the last thing the user did."""

import json

import frappe
from frappe import _
from frappe.utils import now

from builder.ai.agent.workspace import get_workspace_class

SCREEN_KEY = "builder_screen:{user}"
# A closed tab sends nothing, so a screen this old is dropped.
SCREEN_SECONDS = 2 * 60 * 60
# The screen context goes into the context of every turn of a chat.
MAX_SCREEN_CONTEXT_CHARS = 4000


@frappe.whitelist(methods=["POST"])
def share_screen(home: str, screen_context: dict | str | None = None) -> None:
	save_screen(home, frappe.parse_json(screen_context) or {})


def save_screen(home: str, screen_context: dict) -> None:
	if not isinstance(screen_context, dict) or len(json.dumps(screen_context)) > MAX_SCREEN_CONTEXT_CHARS:
		frappe.throw(
			_("The screen context is too large. Keep it under {0} characters of JSON.").format(
				MAX_SCREEN_CONTEXT_CHARS
			)
		)
	screen_keys = get_workspace_class(home).screen_keys
	if unknown := sorted(set(screen_context) - set(screen_keys)):
		frappe.throw(
			_("The workspace of {0} takes no screen context key {1}. It takes: {2}.").format(
				home, ", ".join(unknown), ", ".join(screen_keys) or _("none")
			)
		)
	frappe.cache.set_value(
		SCREEN_KEY.format(user=frappe.session.user),
		{"home": home, "screen_context": screen_context, "at": now()},
		expires_in_sec=SCREEN_SECONDS,
	)


def get_shared_screen() -> dict | None:
	"""The screen the user's tab sent last: home, screen_context, and the time it came (at)."""
	return frappe.cache.get_value(SCREEN_KEY.format(user=frappe.session.user))
