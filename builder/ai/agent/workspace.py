"""Workspaces: what each app gives Bob, through the builder_agent_workspace hook, and the work a
turn holds there. An AgentWorkspace works at three levels:

- The app (class level): its name, its tools, its guide, and what it tells about one of its pages.
  Every turn gets those of every installed app, at every home, after Builder's own. An agent
  outside Builder gets them too.
- The app's screen (class level too): the keys of its plugin's screen, and what they show in words.
  At the homes of the app's plugin, the turn's context tells it.
- A turn (an instance): the state the turn holds there across rounds. Builder's PageWorkspace is
  in every turn. A turn opens the workspace of the screen's app when it starts, and Bob opens any
  other with open_workspace. A tool that sets require_workspace runs only while its workspace is
  open, and the runner closes every workspace when the turn ends, however it ends.

Every tool schema and guide is in every turn, so opening a workspace never changes the prompt the
provider caches: what Bob reads about it comes back as the open_workspace result."""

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
	from builder.ai.agent.registry import Tool, ToolContext
	from builder.ai.screen import ScreenContext


class TurnBlocked(Exception):
	"""Raised by AgentWorkspace.open when the turn can't start. The message is shown to the user."""


@dataclass
class Card:
	"""A message that asks for the user's OK. The runner posts it after the reply, so it is
	the chat's last message: only that one takes a click."""

	text: str
	metadata: dict


# Builder's own homes. A plugin's home is named by the plugin.
BUILDER_HOMES = (PAGE_KIND, "dashboard")


def get_screen_workspace(home: str) -> type["AgentWorkspace"] | None:
	"""The workspace of the app whose plugin shows the screen at a plugin's home. None at Builder's
	homes, and for a plugin whose app gives no workspace."""
	kind = home_kind(home)
	if kind in BUILDER_HOMES:
		return None
	# a dev server loads its plugin only while the installation is disabled (plugins/development.py)
	if not find_installation(kind, enabled_only=not frappe.conf.get("developer_mode")):
		frappe.throw(_("Bob has no chat home {0}").format(home))
	app = get_plugin_app(kind)
	paths = frappe.get_hooks("builder_agent_workspace", app_name=app) if app else []
	return load_workspace_class(paths[-1]) if paths else None


def get_app_workspaces() -> list[tuple[str, type["AgentWorkspace"]]]:
	"""Each installed app that gives a workspace, with its workspace, in the order of the installed
	apps. Their tools open the prompt the provider caches, so the order must stay fixed."""
	return [
		(app, load_workspace_class(paths[-1]))
		for app in frappe.get_installed_apps()
		if (paths := frappe.get_hooks("builder_agent_workspace", app_name=app))
	]


def get_installed_workspaces() -> list[type["AgentWorkspace"]]:
	return [workspace for _, workspace in get_app_workspaces()]


def get_workspace_classes() -> dict[str, type["AgentWorkspace"]]:
	"""Every workspace Bob can open, by the name he opens it with: <app>/<name>. Builder puts the
	app in front, so two apps never clash. A workspace with no name can't be opened by name."""
	from builder.ai.agent.page.workspace import PageWorkspace

	workspaces = [("builder", PageWorkspace), *get_app_workspaces()]
	return {f"{app}/{workspace.name}": workspace for app, workspace in workspaces if workspace.name}


def get_app_guides() -> str:
	"""Every installed app's guide, for Bob's system prompt: under the app's name, with the name
	Bob opens its workspace by."""
	guides = []
	for app, workspace in get_app_workspaces():
		if not workspace.guide:
			continue
		opens = f"\nOpen its workspace with open_workspace('{app}/{workspace.name}', <target>)."
		guides.append(f"## {app}{opens if workspace.name else ''}\n{workspace.guide}")
	return "\n\n".join(guides)


def load_workspace_class(path: str) -> type["AgentWorkspace"]:
	workspace_class = frappe.get_attr(path)
	if not issubclass(workspace_class, AgentWorkspace):
		frappe.throw(_("{0} is not a Bob workspace").format(path))
	return workspace_class


class AgentWorkspace:
	# The app: every turn, at every home.

	# What Bob calls the workspace in open_workspace, after the app's name: <app>/<name>. Builder
	# writes the full name above the app's guide in Bob's system prompt.
	name: str = ""

	# What the app is for and how to use its tools. It joins Bob's system prompt, which the
	# provider caches, so it holds no site data: get_page_context and the screen tell that.
	guide: str = ""

	@classmethod
	def get_tools(cls) -> list["Tool"]:
		"""The app's tools."""
		return []

	@classmethod
	def get_page_context(cls, page_id: str) -> str | None:
		"""What the turn's page is to the app, if it is one of the app's pages. None for nothing."""
		return None

	# The app's screen, at its plugin's homes.

	# The keys of the screen context it takes, besides home. ScreenContext.save refuses any other
	# key, but the editor's.
	screen_keys: tuple[str, ...] = ()

	@classmethod
	def get_screen_text(cls, values: dict) -> str:
		"""What the screen shows, told from its screen_keys in words. "" for nothing."""
		return ""

	# A turn: one per turn.

	# The page the turn works on: each app tells what it is to the app (get_page_context).
	page_id: str | None = None

	# What a tool that requires this workspace returns while the turn does not have it open.
	# "" says to open it with open_workspace.
	NOT_OPEN = ""

	# Whether the tools that require this workspace can run. open sets it, close clears it.
	is_open = False

	def __init__(self, screen_context: "ScreenContext"):
		# The user's screen when they sent the message: its home, and what it shows.
		self.screen_context = screen_context

	@property
	def context_providers(self) -> tuple["ContextProvider", ...]:
		"""What the model reads about this turn's work and screen. Every app's page context
		comes after it."""
		return ()

	def open(self, turn: "AgentRunner") -> None:
		"""Open at the start of a turn on the app's screen: take what the workspace's tools need.
		Raise TurnBlocked when it can't open."""
		self.is_open = True

	def take(self, turn: "ToolContext", target: str | None) -> str:
		"""Open on what Bob names in open_workspace, and return what Bob reads about it. A
		"FAILED: …" result leaves it closed."""
		self.is_open = True
		return ""

	def select(self, args: dict) -> str | None:
		"""Before a tool that requires this workspace runs: point the workspace at what the call
		names, or return why it can't run."""
		return None

	def reply(self, turn: "AgentRunner", text: str, status: str) -> tuple[str, dict, Card | None]:
		"""The turn's reply as the workspace tells it: the text, what to add to its metadata,
		and a card to post after it. `status` is how the turn ended: "complete",
		"cancelled" or "error"."""
		return text, {}, None

	def close(self, turn: "AgentRunner") -> None:
		"""Free what open took. Runs however the turn ended."""
		self.is_open = False
