"""What a turn works on and changes. A turn has at most one workspace: the runner opens
it before the turn, sends it the client ops of each round, and closes it when the turn
ends, however the turn ends."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner


class TurnBlocked(Exception):
	"""Raised by Workspace.open when the turn can't start. The message is shown to the user."""


class Workspace:
	def open(self, turn: "AgentRunner") -> None:
		"""Take what the turn needs, such as a lock and a working copy."""

	def apply_ops(self, turn: "AgentRunner", ops: list[dict]) -> tuple[dict[int, str], list[dict]]:
		"""Apply a round's client ops. Returns (tool result per op, accepted ops)."""
		raise NotImplementedError

	def before_tool(self, turn: "AgentRunner", tool_name: str) -> None:
		"""Runs before a server tool's handler, for example to snapshot what it may change."""

	def after_tool(self, turn: "AgentRunner", tool_name: str) -> list[dict]:
		"""Runs after a server tool's handler. Returns the client ops it applied."""
		return []

	def reply_metadata(self, turn: "AgentRunner") -> dict:
		"""What to add to the metadata of the turn's reply."""
		return {}

	def close(self, turn: "AgentRunner") -> None:
		"""Free what open took."""
