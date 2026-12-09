"""What a turn works on and changes. A turn has one workspace: the runner opens it before
the turn and closes it when the turn ends, however the turn ends.

A chat's home decides its workspace. Builder's own kinds map to their Workspace class. Any
other kind is the name of an enabled plugin, and its homes work as the dashboard does."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

import frappe
from frappe import _

from builder.ai.session import PAGE_KIND, home_kind
from builder.plugins.access import find_installation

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
	def context_providers(self) -> tuple["ContextProvider", ...]:
		"""What the model reads about this place, before the context every turn has. An
		override keeps super()'s, or the apps' builder_agent_context text goes."""
		from builder.ai.agent.context import AgentContext, ScreenContext

		return (ScreenContext(self), AgentContext())

	@property
	def has_unfinished_work(self) -> bool:
		"""A step the turn must take before a closing reply may end it."""
		return False

	@property
	def prompt(self) -> str:
		"""Bob's system prompt in this place: who Bob is, how Bob works, what the place is for."""
		from builder.ai.prompts import Prompts

		return Prompts.AGENT_CORE

	@property
	def registry(self) -> "ToolRegistry":
		"""The tools Bob may call in this place."""
		from builder.ai.agent.registry import build_default_registry

		return build_default_registry()

	@property
	def event_tags(self) -> dict:
		"""Fields every event of the turn carries."""
		return {}

	def open(self, turn: "AgentRunner") -> None:
		"""Take what the turn needs, such as a lock and a working copy."""

	def before_tool(self, turn: "AgentRunner", tool: "Tool") -> str | None:
		"""Runs before a server or terminal tool's handler, for example to snapshot what it
		may change. Returns why the tool must not run now, or None."""

	def describe_changes(self, operations: list[dict]) -> str:
		"""What the turn's changes did, in words, for a round or a reply with none of its own."""
		n = len(operations)
		return f"Made {n} change{'s' if n != 1 else ''}"

	def reply(self, turn: "AgentRunner", text: str, status: str) -> tuple[str, dict, Card | None]:
		"""The turn's reply as the workspace tells it: the text, what to add to its metadata,
		and a card to post after it. `status` is how the turn ended: "complete",
		"cancelled" or "error"."""
		return text, {}, None

	def after_reply(self, turn: "AgentRunner") -> None:
		"""Runs after the reply of a turn that completed."""

	def close(self, turn: "AgentRunner") -> None:
		"""Free what open took."""
