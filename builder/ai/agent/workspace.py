"""What a turn works on and changes. A turn has at most one workspace: the runner opens
it before the turn, sends it the client ops of each round, and closes it when the turn
ends, however the turn ends."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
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


class Workspace:
	# The page whose editor shows the chat. The turn's events go to that page's channel.
	open_page_id: str | None = None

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
