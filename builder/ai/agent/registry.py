"""Tool registry for the Builder AI agent.

Every capability the agent has is a `Tool`. A tool declares its OpenAI-style
function schema and a *side* that tells the loop how to handle a call to it:

  - "client":   a page edit (block ops, scripts). The loop applies it to the
                authoritative server-side WorkingTree first, then mirrors the
                accepted ops to the editor canvas (a live view).
  - "server":   the loop runs `handler(ctx, args)` immediately and feeds the
                returned string back to the model as a tool result, then loops.
  - "terminal": the call ends the turn and hands control back to the user
                (e.g. ask a clarifying question, propose a plan). The loop calls
                `handler(ctx, args)` to emit the appropriate event and stops.

A tool may additionally produce a large *streamed artifact* (e.g. a full page
of markup). Such a tool sets `artifact` + `generator`: when the conversational
model calls it, the loop hands execution to the generator, which produces the
artifact on the heavy model and streams it to the client as content (reliable),
then returns the canonical client op(s) to apply. The agent calling the tool is
the signal to generate — no out-of-band state decides it.

Adding a capability = registering one `Tool`. The loop never changes.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import frappe

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner

if TYPE_CHECKING:
	# pending imports this module, so its PendingAction is for type checkers only
	from builder.ai.agent.pending import PendingAction

ToolSide = Literal["client", "server", "terminal"]


@dataclass
class Tool:
	name: str
	side: ToolSide
	description: str
	parameters: dict
	# Required for "server" and "terminal" tools; ignored for "client" tools.
	# Signature: handler(ctx, args: dict) -> str | None
	handler: Callable | None = None
	# When set, this tool produces a streamed artifact of the given kind (e.g.
	# "page_markup"). The loop runs `generator(ctx, args) -> (result, ops)` instead of
	# emitting a plain client op; the generator streams the artifact as content
	# and returns the canonical client op(s) to apply. None = ordinary tool.
	artifact: str | None = None
	generator: Callable | None = None
	# A skill-bound tool is offered only once its skill is in the model's context:
	# rarely used schemas stay off the rounds that never need them.
	skill: str | None = None
	# The step's line in the chat, (while running, once done). The fallback, the tool's name,
	# speaks the tool API ("Get doctype schema"), not the user's words.
	label: tuple[str, str] | None = None
	# describe(ctx, args) -> (running, done) | None: the step's line when it depends on the
	# call ("Read block: Hero"). None falls back to label. A handler whose result decides
	# the line sets it with ctx.events.set_done_summary.
	describe: Callable | None = None
	# For a tool the user approves first: Bob's turn calls only this, and the handler runs on Apply.
	# It returns a PendingAction to ask, a text for Bob, or None when no approval is needed.
	needs_approval: Callable[[Any, dict], "PendingAction | str | None"] | None = None
	# available(ctx) -> bool: whether the tool can work for this turn's user and model.
	# One that can't is left out of the schemas, so the model never plans around it.
	available: Callable | None = None

	def __post_init__(self):
		# only a terminal tool ends the turn, which a card needs
		if self.needs_approval and self.side != "terminal":
			raise ValueError(f"{self.name} has needs_approval, so its side must be terminal")

	def step_labels(self, ctx: "AgentRunner", args: dict) -> tuple[str, str]:
		"""The step's line in the chat, while running and once done. Written for someone who
		asked for a web page, not someone who knows the tool API."""
		if self.describe and (labels := self.describe(ctx, args or {})):
			return labels
		readable = self.name.replace("_", " ").capitalize()
		return self.label or (readable, readable)

	def schema(self) -> dict:
		return {
			"type": "function",
			"function": {
				"name": self.name,
				"description": self.description,
				"parameters": self.parameters,
			},
		}


class ToolRegistry:
	def __init__(self):
		self._tools: dict[str, Tool] = {}
		# tools a hosting app took away: a call to one is refused, never run as an unknown client op
		self.withheld: set[str] = set()

	def register(self, tool: Tool) -> Tool:
		self._tools[tool.name] = tool
		return tool

	def extend(self, tools: list[Tool]) -> None:
		for tool in tools:
			self.register(tool)

	def get(self, name: str) -> Tool | None:
		return self._tools.get(name)

	def side(self, name: str) -> ToolSide:
		tool = self._tools.get(name)
		return tool.side if tool else "client"

	def schemas(self, skills: set[str] | None = None, hidden: frozenset[str] = frozenset()) -> list[dict]:
		return [
			tool.schema()
			for tool in self._tools.values()
			if tool.name not in hidden and (not tool.skill or tool.skill in (skills or ()))
		]

	def unavailable(self, ctx: "AgentRunner") -> frozenset[str]:
		return frozenset(
			tool.name
			for tool in self._tools.values()
			if (tool.available and not tool.available(ctx))
			or not (ctx.workspace.is_available(tool) if ctx.workspace else tool.side != "client")
		)

	def names(self) -> list[str]:
		return list(self._tools)

	def keep_only(self, names: set[str]) -> None:
		self.withheld |= set(self._tools) - names
		self._tools = {name: tool for name, tool in self._tools.items() if name in names}


def build_default_registry() -> ToolRegistry:
	"""Assemble the registry from the tool modules. Imported lazily to avoid
	import cycles (tool handlers reference the agent context type)."""
	from builder.ai.agent.tools import (
		blocks,
		components,
		conversation,
		data,
		forms,
		generate,
		images,
		memory,
		pages,
		plugins,
		preview,
		python,
		query,
		scripts,
		settings,
		skills,
		web,
	)

	registry = ToolRegistry()
	registry.extend(generate.TOOLS)
	registry.extend(blocks.TOOLS)
	registry.extend(pages.TOOLS)
	registry.extend(query.TOOLS)
	registry.extend(scripts.TOOLS)
	registry.extend(conversation.TOOLS)
	registry.extend(memory.TOOLS)
	registry.extend(data.TOOLS)
	registry.extend(python.TOOLS)
	registry.extend(forms.TOOLS)
	registry.extend(settings.TOOLS)
	registry.extend(images.TOOLS)
	registry.extend(web.TOOLS)
	registry.extend(preview.TOOLS)
	registry.extend(components.TOOLS)
	registry.extend(skills.TOOLS)
	registry.extend(plugins.TOOLS)
	# the tools installed apps give Bob, through the builder_agent_tools hook
	for method in frappe.get_hooks("builder_agent_tools"):
		registry.extend(frappe.get_attr(method)())
	if (allowed := allowed_tool_names()) is not None:
		registry.keep_only(allowed)
	return registry


def allowed_tool_names() -> set[str] | None:
	"""The tools hosting apps let the agent have, the union of what each builder_allowed_agent_tools hook answers;
	None when no hook limits them. A hook that answers None has no say, as frappe.page's does on a site
	where it lets the agent keep every tool."""
	answers = [frappe.get_attr(method)() for method in frappe.get_hooks("builder_allowed_agent_tools")]
	limits = [set(answer) for answer in answers if answer is not None]
	return set().union(*limits) if limits else None
