"""What Bob's tools get when an outside agent calls them. In a chat one turn makes many calls, and its
runner keeps the working page, the lock and the style sets between them. Here each call is a request of its
own, so it opens the page itself, and the style sets wait in Redis for the agent's next call on that version of
the page."""

import time

import frappe

from builder.ai import markup
from builder.ai.agent.clock import TurnClock
from builder.ai.agent.events import TurnEvents
from builder.ai.agent.page.working_page import WorkingPage
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import ToolContext, build_default_registry
from builder.ai.agent.tree import WorkingTree
from builder.ai.attachments import TurnImages
from builder.ai.documents import TurnDocuments
from builder.ai.llm import Effort
from builder.ai.page_writer import load_page_root
from builder.ai.screen import ScreenContext
from builder.ai.session import page_home
from builder.ai.snapshots import AGENT_SNAPSHOT_TYPE

# A call is one short request. The lock outlives it only when its worker dies.
LOCK_SECONDS = 120
STYLE_SETS_KEY = "builder_mcp_style_sets:{user}:{page}:{version}"
STYLE_SETS_SECONDS = 2 * 60 * 60
# An agent's writes to a page share one snapshot until it leaves the page alone this long.
AGENT_SNAPSHOT_KEY = "builder_mcp_agent_snapshot:{user}:{page}"
AGENT_SNAPSHOT_SECONDS = 30 * 60


class AgentToolContext(ToolContext):
	"""The agent's own model is not known here. MCP clients take images, and drop them for a model that can't."""

	sees_images = True


class AgentWorkingPage(WorkingPage):
	"""Bob keeps one snapshot per page and chat turn, for its Revert button. An agent has no turn, so its writes
	in a row share the snapshot that its first write made, which Version History shows."""

	revert_label = "Autosave (MCP)"
	revert_snapshot_type = AGENT_SNAPSHOT_TYPE

	def open(self, turn: ToolContext, lock_ttl: int) -> None:
		super().open(turn, lock_ttl)
		key = AGENT_SNAPSHOT_KEY.format(user=frappe.session.user, page=self.page_id)
		# ensure_revert_snapshot makes a new snapshot only when this one is gone
		self.revert_snapshot = frappe.cache.get_value(key)
		# A rollback takes the snapshot this call made.
		frappe.db.after_commit.add(
			lambda: frappe.cache.set_value(key, self.revert_snapshot, expires_in_sec=AGENT_SNAPSHOT_SECONDS)
		)


class AgentPageWorkspace(PageWorkspace):
	working_page_class = AgentWorkingPage


def build_context(page_id: str | None) -> AgentToolContext:
	workspace = AgentPageWorkspace(ScreenContext(page_home(page_id) if page_id else "dashboard"))
	effort = Effort()
	return AgentToolContext(
		workspace=workspace,
		events=TurnEvents(frappe.session.user, None, workspace.event_tags),
		tools=build_default_registry(),
		user=frappe.session.user,
		session_id=None,
		# no tool offered here calls a model
		model="",
		loop_model="",
		api_key="",
		effort=effort,
		clock=TurnClock(effort.turn_budget),
		images=TurnImages(),
		documents=TurnDocuments(),
		attached_skills=set(),
		attach_skill=lambda name, reason: f"{reason}: read_guide('{name}') first.",
		require_skill=lambda name: None,
		record_usage=lambda *args, **kwargs: None,
		stop_requested=lambda: None,
		interruptible_sleep=time.sleep,
		# the request commits when it ends, and no tool offered here streams a model
		checkpoint=lambda: None,
		# each call names its page
		open_workspace=lambda name, target: "FAILED: name the page with the tool's `page` argument.",
	)


def open_page(ctx: AgentToolContext, reads_only: bool) -> None:
	"""Load the working page. A write also takes the lock that Bob's turns take, and raises TurnBlocked
	when one of them has it."""
	workspace = ctx.workspace
	if reads_only:
		workspace.tree = WorkingTree(load_page_root(workspace.page_id))
	else:
		workspace.page.open(ctx, LOCK_SECONDS)
		# Not before the commit: the next writer would load the page without this call's change.
		frappe.db.after_commit.add(workspace.page.close)
		frappe.db.after_rollback.add(workspace.page.close)
	key = style_sets_key(workspace.page_id, get_page_version(workspace.page_id))
	workspace.style_sets = frappe.cache.get_value(key) or {}


def get_page_version(page_id: str) -> str:
	"""The page's blocks as a short mark. An agent sends back the version it last saw with each change, so a
	change written for a page someone else changed since is refused."""
	return markup.page_mark(load_page_root(page_id))


def keep_style_sets(ctx: AgentToolContext, version: str) -> None:
	"""An edit may name a style set ($s1) that an earlier read of this version of the page showed."""
	key = style_sets_key(ctx.workspace.page_id, version)
	frappe.cache.set_value(key, ctx.workspace.style_sets, expires_in_sec=STYLE_SETS_SECONDS)


def style_sets_key(page_id: str, version: str) -> str:
	return STYLE_SETS_KEY.format(user=frappe.session.user, page=page_id, version=version)
