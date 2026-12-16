"""What each app gives Bob, through the builder_agent_workspace hook. An AgentWorkspace works at
two levels:

- The app (class methods): its tools and its guide. Every turn gets those of every installed app,
  at every home, after Builder's own. An agent outside Builder gets them too.
- The app's home (an instance): what the user's screen shows and how a turn there starts and ends.
  A chat's home decides the one open in a turn. Builder's homes, and a plugin whose app gives no
  workspace, open a PageWorkspace.

The runner puts the turn together: Bob's system prompt, every app's tools, then the home's context
before every app's guide."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

import frappe
from frappe import _

from builder.ai.session import PAGE_KIND, home_kind
from builder.plugins.access import find_installation
from builder.plugins.app_plugins import get_plugin_app

if TYPE_CHECKING:
	from builder.ai.agent.context import ContextProvider
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.registry import Tool


class TurnBlocked(Exception):
	"""Raised by AgentWorkspace.open when the turn can't start. The message is shown to the user."""


@dataclass
class Card:
	"""A message that asks for the user's OK. The runner posts it after the reply, so it is
	the chat's last message: only that one takes a click."""

	text: str
	metadata: dict


PAGE_WORKSPACE = "builder.ai.agent.page.workspace.PageWorkspace"
WORKSPACES = {PAGE_KIND: PAGE_WORKSPACE, "dashboard": PAGE_WORKSPACE}
PLUGIN_WORKSPACE = PAGE_WORKSPACE


def get_workspace_class(home: str) -> type["AgentWorkspace"]:
	kind = home_kind(home)
	path = WORKSPACES.get(kind)
	# a dev server loads its plugin only while the installation is disabled (plugins/development.py)
	if not path and find_installation(kind, enabled_only=not frappe.conf.get("developer_mode")):
		path = get_plugin_workspace_path(kind)
	if not path:
		frappe.throw(_("Bob has no workspace for the chat home {0}").format(home))
	workspace_class = load_workspace_class(path)
	# every turn has Builder's page tools, which work on a PageWorkspace's working page
	if not issubclass(workspace_class, frappe.get_attr(PAGE_WORKSPACE)):
		frappe.throw(_("{0} opens at a chat home, so it must be a PageWorkspace").format(path))
	return workspace_class


def get_plugin_workspace_path(plugin: str) -> str:
	app = get_plugin_app(plugin)
	paths = frappe.get_hooks("builder_agent_workspace", app_name=app) if app else []
	return (paths or [PLUGIN_WORKSPACE])[-1]


def get_installed_workspaces() -> list[type["AgentWorkspace"]]:
	"""The workspace of each installed app, in the order of the installed apps. Their tools open
	the prompt the provider caches, so the order must stay fixed."""
	return [
		load_workspace_class(paths[-1])
		for app in frappe.get_installed_apps()
		if (paths := frappe.get_hooks("builder_agent_workspace", app_name=app))
	]


def load_workspace_class(path: str) -> type["AgentWorkspace"]:
	workspace_class = frappe.get_attr(path)
	if not issubclass(workspace_class, AgentWorkspace):
		frappe.throw(_("{0} is not a Bob workspace").format(path))
	return workspace_class


class AgentWorkspace:
	# The app: every turn, at every home.

	@classmethod
	def get_tools(cls) -> list["Tool"]:
		"""The app's tools."""
		return []

	@classmethod
	def get_guide(cls, page_id: str | None) -> str | None:
		"""What the app is for and how to use its tools, and the turn's page if it is one of
		the app's. `page_id` is None for a turn without a page. None for nothing."""
		return None

	# The app's home: one per turn.

	# The screen_context keys this home takes and tells. save_screen refuses any other key.
	screen_keys: tuple[str, ...] = ()

	# The page the turn works on: every app's guide is about it.
	page_id: str | None = None

	def __init__(self, home: str, screen_context: dict | None = None):
		self.home = home
		# What the user's screen shows, as the chat panel sent it with the message: screen_keys only.
		self.screen_context = screen_context or {}

	@property
	def context_providers(self) -> tuple["ContextProvider", ...]:
		"""What the model reads about this home, such as its screen_keys in words. Every app's
		guide comes after it."""
		return ()

	def open(self, turn: "AgentRunner") -> None:
		"""Take what the turn needs, such as a lock and a working copy. Raise TurnBlocked
		when the turn can't start."""

	def reply(self, turn: "AgentRunner", text: str, status: str) -> tuple[str, dict, Card | None]:
		"""The turn's reply as the workspace tells it: the text, what to add to its metadata,
		and a card to post after it. `status` is how the turn ended: "complete",
		"cancelled" or "error"."""
		return text, {}, None

	def close(self, turn: "AgentRunner") -> None:
		"""Free what open took. Runs however the turn ended."""
