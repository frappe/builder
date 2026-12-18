"""The context a turn starts with. Each provider gives one part of the context message,
or "" when it has nothing for this turn."""

from typing import TYPE_CHECKING

import frappe

from builder.ai.session import AISession

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.workspace import AgentWorkspace


class ContextProvider:
	"""One part of a turn's context. Only text is required."""

	def text(self, turn: "AgentRunner") -> str:
		raise NotImplementedError

	def user_prompt_addon(self, turn: "AgentRunner") -> str:
		"""Instructions about this request, added under what the user typed, or "".
		The context holds facts. This holds what the model must do with this request."""
		return ""


class GuideContext(ContextProvider):
	"""What the turn's page is to each installed app (AgentWorkspace.get_page_context). The apps'
	guides are in the system prompt."""

	def __init__(self, page_id: str | None = None):
		self.page_id = page_id

	def text(self, turn: "AgentRunner") -> str:
		from builder.ai.agent.workspace import get_installed_workspaces

		# deprecated: builder_agent_context. Phase it out once apps moved to their workspace.
		legacy = [
			frappe.get_attr(method)(self.page_id) for method in frappe.get_hooks("builder_agent_context")
		]
		workspaces = get_installed_workspaces() if self.page_id else []
		contexts = [workspace.get_page_context(self.page_id) for workspace in workspaces]
		return "\n\n".join(text for text in (*legacy, *contexts) if text)


class AppScreenContext(ContextProvider):
	"""What a plugin's screen shows, in the words of its app's workspace."""

	def __init__(self, workspace: type["AgentWorkspace"], screen_context: dict):
		self.workspace = workspace
		self.screen_context = screen_context

	def text(self, turn: "AgentRunner") -> str:
		return self.workspace.get_screen_text(self.screen_context)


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


# Every turn has these, after the home's context and the apps' page context.
CONTEXT_PROVIDERS = (MemoryContext(), PluginsContext())
