"""What the user's Builder tab shows, as one screen context: its home, and the values of the screen keys
there. Bob's chat sends it with each message. The tab also sends it each time it changes, for agents
outside Builder, whose messages never pass through Builder. Both land here, so the copy kept is the
screen of the last thing the user did."""

import json
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.utils import now

from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.workspace import get_screen_workspace
from builder.ai.session import home_kind, page_of

if TYPE_CHECKING:
	from builder.ai.agent.workspace import AgentWorkspace

SCREEN_KEY = "builder_screen_context:{user}"
# A closed tab sends nothing, so a screen this old is dropped.
SCREEN_SECONDS = 2 * 60 * 60
# The screen context goes into the context of every turn of a chat.
MAX_SCREEN_CONTEXT_CHARS = 4000


class ScreenContext:
	"""Where the user's screen is (home) and what it shows there (values, in its screen keys). Sent and
	stored as one dict, with home as one of its keys. Data, not a ContextProvider."""

	def __init__(self, home: str, values: dict | None = None):
		self.home = home
		self.values = values or {}

	@classmethod
	def from_dict(cls, data: dict, home: str | None = None) -> "ScreenContext":
		if not isinstance(data, dict) or not (screen_home := data.get("home") or home):
			frappe.throw(_("The screen context has no home."))
		return cls(screen_home, {key: value for key, value in data.items() if key != "home"})

	def as_dict(self) -> dict:
		return {"home": self.home, **self.values}

	@property
	def page_id(self) -> str | None:
		return page_of(self.home)

	@property
	def app(self) -> type["AgentWorkspace"] | None:
		"""The workspace of the app whose plugin shows the screen. None on Builder's own screens."""
		return get_screen_workspace(self.home)

	@property
	def keys(self) -> tuple[str, ...]:
		"""The keys values may hold: the editor's, then those of the app whose plugin shows the screen."""
		app = self.app
		return (*PageWorkspace.screen_keys, *(app.screen_keys if app else ()))

	def describe(self) -> str:
		"""Its home in the model's words."""
		if page_id := self.page_id:
			return f"the page '{frappe.db.get_value('Builder Page', page_id, 'page_title') or page_id}'"
		return (
			"the dashboard" if self.home == "dashboard" else f"a screen of the plugin {home_kind(self.home)}"
		)

	def save(self) -> None:
		"""Keep it as the screen the user's tab shows. Refuses a home Bob does not have, and keys its
		screen does not take."""
		if len(json.dumps(self.as_dict())) > MAX_SCREEN_CONTEXT_CHARS:
			frappe.throw(
				_("The screen context is too large. Keep it under {0} characters of JSON.").format(
					MAX_SCREEN_CONTEXT_CHARS
				)
			)
		keys = self.keys
		if unknown := sorted(set(self.values) - set(keys)):
			frappe.throw(
				_("The screen at {0} has no screen context key {1}. It takes: {2}.").format(
					self.home, ", ".join(unknown), ", ".join(keys) or _("none")
				)
			)
		frappe.cache.set_value(
			SCREEN_KEY.format(user=frappe.session.user),
			{"screen_context": self.as_dict(), "at": now()},
			expires_in_sec=SCREEN_SECONDS,
		)


@frappe.whitelist(methods=["POST"])
def share_screen(screen_context: dict | str | None = None, home: str | None = None) -> None:
	ScreenContext.from_dict(frappe.parse_json(screen_context) or {}, home=home).save()


def get_shared_screen() -> dict | None:
	"""The screen the user's tab sent last: screen_context, and the time it came (at)."""
	shared = frappe.cache.get_value(SCREEN_KEY.format(user=frappe.session.user))
	if shared and (home := shared.get("home")):
		return {"screen_context": {"home": home, **shared["screen_context"]}, "at": shared["at"]}
	return shared
