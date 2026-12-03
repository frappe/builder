"""What a turn works on and changes. A turn has at most one workspace: the runner opens
it before the turn, sends it the client ops of each round, and closes it when the turn
ends, however the turn ends."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.registry import Tool


class TurnBlocked(Exception):
	"""Raised by Workspace.open when the turn can't start. The message is shown to the user."""


class Workspace:
	def open(self, turn: "AgentRunner") -> None:
		"""Take what the turn needs, such as a lock and a working copy."""

	def apply_ops(self, turn: "AgentRunner", ops: list[dict]) -> tuple[dict[int, str], list[dict]]:
		"""Apply a round's client ops. Returns (tool result per op, accepted ops)."""
		raise NotImplementedError

	def is_held(self, op: dict) -> bool:
		"""True when the workspace holds this tool call for the user's OK at the end of
		the turn, in place of running it now."""
		return False

	def hold(self, turn: "AgentRunner", op: dict) -> str:
		"""Check a held tool call and keep it. Returns the tool result."""
		raise NotImplementedError

	def before_tool(self, turn: "AgentRunner", tool: "Tool") -> str | None:
		"""Runs before a server or terminal tool's handler, for example to snapshot what it
		may change. Returns why the tool must not run now, or None."""

	def after_tool(self, turn: "AgentRunner", tool_name: str) -> list[dict]:
		"""Runs after a server tool's handler. Returns the client ops it applied."""
		return []

	def reply_text(self, turn: "AgentRunner", text: str, status: str) -> str:
		"""The turn's reply, with what the workspace adds to it. `status` is how the turn
		ended: "complete", "cancelled" or "error"."""
		return text

	def reply_metadata(self, turn: "AgentRunner") -> dict:
		"""What to add to the metadata of the turn's reply."""
		return {}

	def after_reply(self, turn: "AgentRunner") -> None:
		"""Runs after the reply of a turn that completed, for example to post a card."""

	def close(self, turn: "AgentRunner") -> None:
		"""Free what open took."""
