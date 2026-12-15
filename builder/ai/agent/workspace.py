"""What a turn works on and changes. A turn has one workspace: the runner opens it before
the turn and closes it when the turn ends, however the turn ends.

Each installed app may give one workspace through the builder_agent_workspace hook. Every
turn gets the tools and the context of every installed workspace, whichever one is open.

A chat's home decides the open workspace. Builder's own kinds map to their Workspace class.
Any other kind is the name of an enabled plugin: the workspace of the app that ships it, or a
PageWorkspace, so its homes work as the dashboard does."""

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
	from builder.ai.agent.registry import Tool, ToolRegistry


class TurnBlocked(Exception):
	"""Raised by Workspace.open when the turn can't start. The message is shown to the user."""


@dataclass
class Card:
	"""A message that asks for the user's OK. The runner posts it after the reply, so it is
	the chat's last message: only that one takes a click."""

	text: str
	metadata: dict


PAGE_WORKSPACE = "builder.ai.agent.page.workspace.PageWorkspace"
WORKSPACES = {PAGE_KIND: PAGE_WORKSPACE, "dashboard": PAGE_WORKSPACE}
PLUGIN_WORKSPACE = PAGE_WORKSPACE


def get_workspace_class(home: str) -> type["Workspace"]:
	kind = home_kind(home)
	path = WORKSPACES.get(kind)
	# a dev server loads its plugin only while the installation is disabled (plugins/development.py)
	if not path and find_installation(kind, enabled_only=not frappe.conf.get("developer_mode")):
		path = get_plugin_workspace_path(kind)
	if not path:
		frappe.throw(_("Bob has no workspace for the chat home {0}").format(home))
	return load_workspace_class(path)


def get_plugin_workspace_path(plugin: str) -> str:
	app = get_plugin_app(plugin)
	paths = frappe.get_hooks("builder_agent_workspace", app_name=app) if app else []
	return (paths or [PLUGIN_WORKSPACE])[-1]


def get_installed_workspaces() -> list[type["Workspace"]]:
	"""The workspace of each installed app, in the order of the installed apps. Their tools open
	the prompt the provider caches, so the order must stay fixed."""
	return [
		load_workspace_class(paths[-1])
		for app in frappe.get_installed_apps()
		if (paths := frappe.get_hooks("builder_agent_workspace", app_name=app))
	]


def load_workspace_class(path: str) -> type["Workspace"]:
	workspace_class = frappe.get_attr(path)
	if not issubclass(workspace_class, Workspace):
		frappe.throw(_("{0} is not a Bob workspace").format(path))
	return workspace_class


class Workspace:
	@classmethod
	def get_app_tools(cls) -> list["Tool"]:
		"""The tools this app gives Bob in every turn, whichever workspace is open."""
		return []

	@classmethod
	def get_app_context(cls, page_id: str | None) -> str | None:
		"""What Bob reads in every turn about this app: what it is for and how to use its tools,
		and the turn's page if it is one of the app's. None for nothing."""
		return None

	def __init__(self, home: str, screen_context: dict | None = None):
		self.home = home
		# What the user's screen shows, as the chat panel sent it with the message.
		self.screen_context = screen_context or {}

	@property
	def context_providers(self) -> tuple["ContextProvider", ...]:
		"""What the model reads while this workspace is open, such as the page tree or the
		screen in words, before the context every turn has. An override starts from super(),
		which holds the screen and every installed workspace's context."""
		from builder.ai.agent.context import AgentContext, ScreenContext

		return (ScreenContext(self.screen_context), AgentContext())

	@property
	def system_prompt(self) -> str:
		"""Bob's system prompt at this home: who Bob is, how Bob works, what the home is for."""
		from builder.ai.prompts import Prompts

		return Prompts.AGENT_CORE

	@property
	def tools(self) -> "ToolRegistry":
		"""The tools Bob may call at this home."""
		from builder.ai.agent.registry import build_default_registry

		return build_default_registry()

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
