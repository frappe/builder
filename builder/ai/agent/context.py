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


class WithheldContext(ContextProvider):
	def text(self, turn: "AgentRunner") -> str:
		"""Bob's instructions name tools a hosting app may take away (builder_allowed_agent_tools), and his next
		steps turn into buttons the user sends as they are: without this he plans and offers work only
		the missing tools do, which then fails when the user takes him up on it."""
		from builder.ai.agent.artifact import may_reach_web
		from builder.ai.agent.reach import reach_context
		from builder.ai.stock_look import LOCAL_FACES

		if not (withheld := sorted(turn.tools.withheld)):
			return ""
		context = (
			f"This site's host leaves you without these tools: {', '.join(withheld)}. Where your "
			"instructions name one, skip that step, or say in a sentence that it can't be done here. "
			"Never offer work only they can do, in a reply or as a next step."
		)
		# his asking rules count the pages an edit reaches, which only the withheld search tools can
		root = turn.workspace.root if turn.workspace else None
		reach = reach_context(turn.page_id, root, withheld)
		context = "\n".join(part for part in (context, reach) if part)
		# a font change needs no skill, and the faces his instructions name load from Google Fonts
		return context if may_reach_web(turn) else f"{context}\n{LOCAL_FACES}"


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


class CarriedSkillContext(ContextProvider):
	def text(self, turn: "AgentRunner") -> str:
		"""The personal-site interview asks one card per turn and skills reset every turn,
		so a turn answering its card gets the skill back."""
		skills = AISession.skills_behind_open_card(turn.session_id)
		if "personal-site" not in skills:
			return ""
		# with the skills it was asked under: on a page with content, new-page isn't attached
		attached = (turn.attach_skill(name, "This turn answers a personal-site card") for name in skills)
		return "\n\n".join(text for text in attached if text)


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
CONTEXT_PROVIDERS = (
	WithheldContext(),
	CarriedSkillContext(),
	MemoryContext(),
	PluginsContext(),
)
