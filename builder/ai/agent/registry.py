"""Tool registry for the Builder AI agent.

Every capability the agent has is a `Tool`. A tool declares its OpenAI-style
function schema and a *side* that tells the loop how to handle a call to it:

  - "server":   the loop runs `handler(ctx, args)` immediately and feeds the
                returned string back to the model as a tool result, then loops.
  - "terminal": the call ends the turn and hands control back to the user
                (e.g. ask a clarifying question, propose a plan). The loop calls
                `handler(ctx, args)` to emit the appropriate event and stops.

A tool may additionally produce a large *streamed artifact* (e.g. a full page
of markup). Such a tool sets `artifact` + `generator`: when the conversational
model calls it, the loop hands execution to the generator, which produces the
artifact on the heavy model and streams it to the client as content (reliable),
then returns the result for the model. The agent calling the tool is the signal
to generate — no out-of-band state decides it.

Every handler, generator and `available` gets a `ToolContext`, never the runner.

Adding a capability = registering one `Tool`. The loop never changes.
"""

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import frappe

if TYPE_CHECKING:
	from builder.ai.agent.clock import TurnClock
	from builder.ai.agent.events import TurnEvents
	from builder.ai.agent.loop import RoundRequest

	# pending imports this module, so its PendingAction is for type checkers only
	from builder.ai.agent.pending import PendingAction
	from builder.ai.agent.workspace import AgentWorkspace
	from builder.ai.attachments import TurnImages
	from builder.ai.documents import TurnDocuments
	from builder.ai.llm import Effort

ToolSide = Literal["server", "terminal"]


@dataclass
class ToolContext:
	"""What a tool gets of its turn: where it works, who asked, the model, and the turn's
	services. The runner builds one per turn, and reads back what the tools leave on it."""

	workspace: "AgentWorkspace"
	events: "TurnEvents"
	tools: "ToolRegistry"
	user: str
	session_id: str | None
	model: str
	loop_model: str
	api_key: str
	effort: "Effort"
	clock: "TurnClock"
	images: "TurnImages"
	documents: "TurnDocuments"
	attached_skills: set[str]
	attach_skill: Callable[[str, str], str]
	require_skill: Callable[[str], str | None]
	record_usage: Callable
	stop_requested: Callable[[], Exception | None]
	interruptible_sleep: Callable[[float], None]
	checkpoint: Callable[[], None]
	# Tools that can't work for this user or model: left out of the schemas.
	unavailable_tools: frozenset[str] = frozenset()
	# Tools the model still sees but may not run now, with why. Kept in the schemas, which
	# the provider caches.
	held_back: dict[str, str] = field(default_factory=dict)
	# Images a tool wants shown to the model, such as a preview screenshot.
	pending_images: list[dict] = field(default_factory=list)
	# Calls whose failure the agent debugger shows.
	tool_failures: list[str] = field(default_factory=list)
	# Cream grounds set_design_token turned back this turn: the same value again is deliberate.
	stock_grounds: set[str] = field(default_factory=set)
	# The user's message this turn, as they wrote it.
	prompt: str = ""
	web_read_count: int = 0
	research_count: int = 0
	web_sources: list[dict] = field(default_factory=list)
	# The text of each page read_url read this turn, headed by its address.
	web_reads: list[str] = field(default_factory=list)
	plugins_written: list[str] = field(default_factory=list)
	# The final reply a tool offered this round, which the model wrote with its call.
	proposed_reply: str = ""
	# The round in progress, on a route where a tool's own model call can continue it (Anthropic's API).
	round_request: "RoundRequest | None" = None

	def propose_reply(self, text: str) -> None:
		self.proposed_reply = text.strip()


@dataclass
class Tool:
	name: str
	side: ToolSide
	description: str
	parameters: dict
	# Signature: handler(ctx, args: dict) -> str | None. An artifact tool has a generator instead.
	handler: Callable | None = None
	# When set, this tool produces a streamed artifact of the given kind (e.g.
	# "page_markup"). The loop runs `generator(ctx, args) -> (result, ops)` instead of
	# emitting a plain client op; the generator streams the artifact as content
	# and returns the canonical client op(s) to apply. None = ordinary tool.
	artifact: str | None = None
	generator: Callable | None = None
	# A skill-bound tool runs only once its skill is in the model's context; a call before that is
	# refused (AgentRunner.require_skill). Its schema is offered all turn: see ToolRegistry.schemas.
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
	# Only reads. A read is not work the reply may claim, and a round with one goes on, so
	# the model sees what it read before the turn ends.
	reads_only: bool = False

	def __post_init__(self):
		# only a terminal tool ends the turn, which a card needs
		if self.needs_approval and self.side != "terminal":
			raise ValueError(f"{self.name} has needs_approval, so its side must be terminal")

	def step_labels(self, ctx: "ToolContext", args: dict) -> tuple[str, str]:
		"""The step's line in the chat, while running and once done. Written for someone who
		asked for a web page, not someone who knows the tool API."""
		if self.describe and (labels := self.describe(ctx, args or {})):
			return labels
		readable = self.name.replace("_", " ").capitalize()
		return self.label or (readable, readable)

	def schema(self) -> dict:
		# said up front, so the model reads the skill before the call rather than after a refusal
		needs = f"Call only after read_skill('{self.skill}'). " if self.skill else ""
		return {
			"type": "function",
			"function": {
				"name": self.name,
				"description": needs + self.description,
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

	def schemas(self, hidden: frozenset[str] = frozenset()) -> list[dict]:
		"""Every tool's schema but the hidden ones, the same in every round of a turn. The tools open the
		prompt the provider caches, and Claude's thinking is bound to them: a tool that appeared mid-turn
		would make the next round write the whole prompt to the cache again, and drop the thinking."""
		return [tool.schema() for tool in self._tools.values() if tool.name not in hidden]

	def unavailable(self, ctx: "ToolContext") -> frozenset[str]:
		return frozenset(
			tool.name for tool in self._tools.values() if tool.available and not tool.available(ctx)
		)

	def names(self) -> list[str]:
		return list(self._tools)

	def keep_only(self, names: set[str]) -> None:
		self.withheld |= set(self._tools) - names
		self._tools = {name: tool for name, tool in self._tools.items() if name in names}


# The order the model reads the tool schemas in. They open the prompt the provider
# caches, so a new order or a tool that comes and goes mid-turn misses that cache.
TOOL_MODULES = (
	"generate",
	"blocks",
	"pages",
	"query",
	"scripts",
	"conversation",
	"memory",
	"data",
	"python",
	"forms",
	"settings",
	"images",
	"web",
	"preview",
	"components",
	"skills",
	"plugins",
)


def build_default_registry() -> ToolRegistry:
	"""Every tool a turn has, at every home: Builder's, then every installed app's. The order is
	fixed, as the tools open the prompt the provider caches. Imported lazily, as tool handlers
	import the loop."""
	from builder.ai.agent.workspace import get_installed_workspaces

	registry = ToolRegistry()
	for name in TOOL_MODULES:
		module = importlib.import_module(f"builder.ai.agent.tools.{name}")
		registry.extend(module.TOOLS)
	# deprecated: builder_agent_tools. Phase it out once apps moved to their workspace.
	for method in frappe.get_hooks("builder_agent_tools"):
		registry.extend(frappe.get_attr(method)())
	for workspace in get_installed_workspaces():
		registry.extend(workspace.get_tools())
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
