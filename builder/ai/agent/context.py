"""The context a turn starts with. Each provider gives one part of the context message,
or "" when it has nothing for this turn."""

import json
from typing import TYPE_CHECKING

import frappe

from builder.ai.session import AISession

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner


class ContextProvider:
	"""One part of a turn's context. Only text is required."""

	def text(self, turn: "AgentRunner") -> str:
		raise NotImplementedError

	def user_prompt_addon(self, turn: "AgentRunner") -> str:
		"""Instructions about this request, added under what the user typed, or "".
		The context holds facts. This holds what the model must do with this request."""
		return ""


class AgentContext(ContextProvider):
	"""The context of every installed app's workspace (Workspace.get_app_context): about the
	app, and about the turn's page, or with None for a chat with no page. The open workspace
	gives the page."""

	def __init__(self, page_id: str | None = None):
		self.page_id = page_id

	def text(self, turn: "AgentRunner") -> str:
		from builder.ai.agent.workspace import get_installed_workspaces

		# deprecated: builder_agent_context. Phase it out once apps moved to their workspace.
		legacy = [
			frappe.get_attr(method)(self.page_id) for method in frappe.get_hooks("builder_agent_context")
		]
		contexts = [workspace.get_app_context(self.page_id) for workspace in get_installed_workspaces()]
		return "\n\n".join(text for text in (*legacy, *contexts) if text)


class MemoryContext(ContextProvider):
	def text(self, turn: "AgentRunner") -> str:
		"""Facts the agent saved in past conversations (see tools/memory.py) — part of
		the cached context block, so remembering costs nothing per-round."""
		from builder.ai.agent.tools.memory import memory_context

		return memory_context()


class PluginsContext(ContextProvider):
	def text(self, turn: "AgentRunner") -> str:
		"""History replays only the chat text, where a plugin shows by its label. Its id lets a
		change read_plugin it in the first round instead of listing every plugin first."""
		if plugins := AISession.plugins_written(turn.session_id):
			return (
				f"Plugins you wrote in this conversation: {', '.join(plugins)}. To change one, read_plugin "
				"it by that name in the same round as read_skill('editor-plugin')."
			)
		return ""


class ScreenContext(ContextProvider):
	"""What the user's screen shows, as the chat panel sent it with the message."""

	def __init__(self, screen: dict):
		self.screen = screen

	def text(self, turn: "AgentRunner") -> str:
		if not self.screen:
			return ""
		return f"The chat panel describes the user's screen:\n{json.dumps(self.screen, indent=1)}"


# Every turn has these. The turn's workspace puts its own (Workspace.context_providers) before
# them, the apps' AgentContext included.
CONTEXT_PROVIDERS = (MemoryContext(), PluginsContext())
