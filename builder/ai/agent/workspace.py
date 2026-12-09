"""What a turn works on and changes. A turn has at most one workspace: the runner opens
it before the turn, sends it the client ops of each round, and closes it when the turn
ends, however the turn ends.

A chat's home decides its workspace. Builder's own kinds map to their Workspace class. Any
other kind is the name of an enabled plugin, and its homes work as the dashboard does."""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import frappe
from frappe import _

from builder.ai.session import PAGE_KIND, home_kind
from builder.plugins.access import find_installation

if TYPE_CHECKING:
	from builder.ai.agent.context import ContextProvider
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.registry import Tool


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
	if not path and find_installation(kind, enabled_only=True):
		path = PLUGIN_WORKSPACE
	if not path:
		frappe.throw(_("Bob has no workspace for the chat home {0}").format(home))
	return frappe.get_attr(path)


class Workspace:
	def __init__(self, home: str, context: dict | None = None):
		self.home = home
		# What the user's screen shows, as the chat panel sent it with the message.
		self.context = context or {}

	@property
	def channel(self) -> str:
		"""Where the turn's events go: the screens that show the home's chats listen there."""
		return self.home

	@property
	def context_providers(self) -> tuple["ContextProvider", ...]:
		"""What the model reads about this place, before the context every turn has. An
		override keeps super()'s, or the apps' builder_agent_context text goes."""
		from builder.ai.agent.context import AgentContext, ScreenContext

		return (ScreenContext(self), AgentContext())

	def screen_text(self) -> str:
		"""The user's screen, from self.context. Override it to tell Bob in words."""
		if not self.context:
			return ""
		return f"The chat panel describes the user's screen:\n{json.dumps(self.context, indent=1)}"

	def is_available(self, tool: "Tool") -> bool:
		"""Whether the model gets the tool in this place. A client tool needs apply_ops."""
		return tool.side != "client"

	@property
	def event_tags(self) -> dict:
		"""Fields every event of the turn carries."""
		return {}

	def open(self, turn: "AgentRunner") -> None:
		"""Take what the turn needs, such as a lock and a working copy."""

	def apply_ops(self, turn: "AgentRunner", ops: list[dict]) -> tuple[dict[int, str], list[dict]]:
		"""Apply a round's client ops. Returns (tool result per op, accepted ops)."""
		raise NotImplementedError

	def before_tool(self, turn: "AgentRunner", tool: "Tool") -> str | None:
		"""Runs before a server or terminal tool's handler, for example to snapshot what it
		may change. Returns why the tool must not run now, or None."""

	def after_tool(self, turn: "AgentRunner", tool_name: str) -> list[dict]:
		"""Runs after a server tool's handler. Returns the client ops it applied."""
		return []

	def reply(self, turn: "AgentRunner", text: str, status: str) -> tuple[str, dict, Card | None]:
		"""The turn's reply as the workspace tells it: the text, what to add to its metadata,
		and a card to post after it. `status` is how the turn ended: "complete",
		"cancelled" or "error"."""
		return text, {}, None

	def after_reply(self, turn: "AgentRunner") -> None:
		"""Runs after the reply of a turn that completed."""

	def close(self, turn: "AgentRunner") -> None:
		"""Free what open took."""
