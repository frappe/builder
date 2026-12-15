"""The page a turn works on and changes: its working tree, the page lock, the Revert
snapshot, and the client ops the model applies to it. Edits to other pages and new
pages wait for the user's OK on a card at the end of the turn (page_changes.py).
A chat at another home, such as the dashboard or a plugin's screen, starts with no page
and can take one to work on (take). A plugin's workspace subclasses this one to keep that."""

from typing import TYPE_CHECKING

import frappe

from builder.ai import locks
from builder.ai.agent.edits import EditScript
from builder.ai.agent.page_changes import PageChanges, page_row
from builder.ai.agent.tree import WorkingTree
from builder.ai.agent.workspace import Card, TurnBlocked, Workspace
from builder.ai.session import page_home, page_of
from builder.ai.snapshots import capture_page_state, save_revert_snapshot

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.registry import Tool

# Tools whose changes a pre-turn snapshot can revert. The snapshot captures blocks +
# page data + client scripts, so block edits AND script create/edit are all undone by
# one "Revert" — no separate "undo script" action. A turn touching none of these (clarify,
# plan, no-op) creates no snapshot and gets no Revert button.
SNAPSHOT_TOOLS = frozenset(
	{
		"edit_page",
		"set_page_blocks",
		"generate_page",
		"set_page_script",
		"update_script",
		"attach_page_script",
		"detach_page_script",
		"write_page_data_script",
	}
)


def on_pages(ctx: "AgentRunner") -> bool:
	"""The `available` of every tool that works on pages: only a PageWorkspace has pages."""
	return isinstance(ctx.workspace, PageWorkspace)


class PageWorkspace(Workspace):
	def __init__(
		self,
		home: str,
		context: dict | None = None,
		page_id: str | None = None,
		next_builds: list[dict] | None = None,
	):
		super().__init__(home, context)
		# The page open in the user's editor, where the chat lives, or None for a chat at
		# another home. The turn works on it, unless it builds a page the user approved.
		self.open_page_id = page_of(home)
		self.page_id = page_id or self.open_page_id
		# The page an off-screen turn builds: every event names it, so the chat can show the
		# whole turn as one line about that page.
		self.build_page = page_row(page_id) if page_id and self.off_screen else None
		# New pages go in the folder of the page open in the editor.
		folder = (
			frappe.db.get_value("Builder Page", self.open_page_id, "project_folder")
			if self.open_page_id
			else ""
		)
		self.page_changes = PageChanges(folder)
		# New pages the user approved that are still to build, one turn each.
		self.next_builds = next_builds or []
		# The authoritative working tree: context, query tools and block edits all read
		# or write it, so edits made this turn are visible to later rounds.
		self.tree: WorkingTree | None = None
		self.lock: tuple[str, str] | None = None
		# The page's state before the turn, not yet snapshotted, and the snapshot doc
		# once the turn changes the page.
		self.pending_state: dict | None = None
		self.revert_snapshot: str | None = None
		# Client ops a server tool queued mid-handler (extract_component's new page tree).
		self.queued_ops: list[dict] = []

	@property
	def off_screen(self) -> bool:
		return self.page_id != self.open_page_id

	@property
	def context_providers(self) -> tuple:
		from builder.ai.agent.context import AgentContext, ScreenContext
		from builder.ai.agent.page.context import PageContext

		return (PageContext(self), ScreenContext(self), AgentContext(self.page_id))

	def is_available(self, tool: "Tool") -> bool:
		# a client tool changes the working page, and a chat off the editor starts with none
		return tool.side != "client" or bool(self.page_id)

	@property
	def event_tags(self) -> dict:
		tags = {"page_id": self.open_page_id} if self.open_page_id else {}
		return {**tags, "build_page": self.build_page} if self.build_page else tags

	def emit_to_canvas(self, turn: "AgentRunner", suffix: str, **kwargs) -> None:
		"""Canvas events reach the editor of the page they change, which is not the chat's
		while Bob builds a page off screen: the user's canvas never shows it."""
		turn.events.emit(suffix, channel=page_home(self.page_id), page_id=self.page_id, **kwargs)

	@property
	def root(self) -> dict | None:
		return self.tree.root if self.tree else None

	def open(self, turn: "AgentRunner") -> None:
		"""Take the page lock for the rest of the turn, so two AI turns can't fight over
		one page, load the tree, and capture the state before any edit for Revert."""
		from builder.ai import page_writer

		if not self.page_id:
			return
		key = locks.page_key(self.page_id)
		token = locks.acquire(key, turn.effort.lock_ttl)
		if token is None:
			raise TurnBlocked("Another AI request is still working on this page. Try again in a moment.")
		self.lock = (key, token)
		self.tree = WorkingTree(page_writer.load_page_root(self.page_id))
		self.pending_state = capture_page_state(self.page_id)

	def new_page_skill(self, turn: "AgentRunner") -> str:
		"""The build guide, when the working page is empty."""
		if not self.page_id or (self.root and self.root.get("children")):
			return ""
		return turn.attach_skill("new-page", "For building on this empty page")

	def take(self, turn: "AgentRunner", page_id: str) -> str:
		"""Take a page as the working page of a turn off the editor, and return what the model
		reads about it. A turn keeps one Revert snapshot, so it takes one page."""
		from builder.ai.agent.context import AgentContext
		from builder.ai.agent.page.context import PageContext

		if self.page_id == page_id:
			return f"'{page_row(page_id)['title']}' is already this turn's working page."
		if self.page_id:
			return "FAILED: this turn has its working page. Finish there; the next turn can take another."
		self.page_id = page_id
		try:
			self.open(turn)
		except TurnBlocked as blocked:
			self.page_id = None
			return f"FAILED: {blocked}"
		# the page's own tools work from here on
		turn.unavailable_tools = turn.registry.unavailable(turn)
		parts = (PageContext(self).text(turn), AgentContext(page_id).text(turn))
		return "\n\n".join(part for part in parts if part)

	def close(self, turn: "AgentRunner") -> None:
		if self.lock:
			locks.release(*self.lock)
			self.lock = None

	def ensure_revert_snapshot(self) -> None:
		"""Snapshot the page's pre-turn state the first time the turn changes it, before
		the change lands, so even a cancelled multi-round edit stays revertable. One
		snapshot per turn."""
		if self.pending_state is None:
			return
		state, self.pending_state = self.pending_state, None
		if snapshot := save_revert_snapshot(self.page_id, state):
			self.revert_snapshot = snapshot

	def apply_ops(self, turn: "AgentRunner", ops: list[dict]) -> tuple[dict[int, str], list[dict]]:
		"""Apply a round's client ops to the tree, the source of truth, then mirror the
		ACCEPTED ones to the canvas and save the draft. Rejected ops are never emitted,
		so the canvas can't apply an edit the server refused. An edit_page script
		expands into the block ops it compiled to. Returns (tool result per op, accepted ops)."""
		results: dict[int, str] = {}
		applied: list[dict] = []
		for op in ops:
			if op["tool_name"] in SNAPSHOT_TOOLS:
				self.ensure_revert_snapshot()
			if op["tool_name"] == "edit_page":
				content, accepted = EditScript(self.tree, turn.style_sets).run(op["args"].get("ops") or "")
			else:
				content = self.tree.apply(op["tool_name"], op["args"])
				accepted = [] if content.startswith("FAILED") else [op]
			results[id(op)] = content
			applied.extend(accepted)
		if applied:
			# Saved before it is mirrored: a draft the hosting app refuses raises here,
			# and never reaches the canvas.
			self.save_draft()
			# after_commit: an op can reference a doc this round created (a component
			# extract). Mirrored early, the canvas fetches it before the checkpoint
			# commit lands and caches a Missing placeholder.
			self.emit_to_canvas(turn, "tool_batch", operations=applied, after_commit=True)
		return results, applied

	def before_tool(self, turn: "AgentRunner", tool: "Tool") -> str | None:
		if tool.side == "terminal" and self.page_changes:
			return (
				"FAILED: this turn prepared changes to other pages, and the card asking the user to "
				"confirm them only appears when the turn ends normally. Finish with your reply now; "
				"ask anything else on your next turn."
			)
		if tool.name in SNAPSHOT_TOOLS:
			self.ensure_revert_snapshot()
		return None

	def queue_client_op(self, op: dict) -> None:
		"""Called by a server tool mid-handler. Applied after the handler, so the canvas
		gets the op after the handler's commit."""
		self.queued_ops.append(op)

	def after_tool(self, turn: "AgentRunner", tool_name: str) -> list[dict]:
		"""Apply the ops the tool queued: snapshot, point the tree at them, save, emit,
		so the canvas updates live and later tools see the tree they already changed."""
		from builder.ai import page_writer

		ops, self.queued_ops = self.queued_ops, []
		if not ops:
			return []
		if any(op["tool_name"] in SNAPSHOT_TOOLS for op in ops):
			self.ensure_revert_snapshot()
		for op in ops:
			if op["tool_name"] == "set_page_blocks":
				# Repair childless component instances or they render as nothing
				# (editor + published alike).
				op["args"]["blocks"] = page_writer.normalize_component_instances(op["args"]["blocks"])
				self.tree.root = op["args"]["blocks"]
		# saved before it is mirrored: a draft the hosting app refuses raises here, and never reaches the canvas
		self.save_draft()
		self.emit_to_canvas(turn, "tool_batch", operations=ops)
		return ops

	def reply(self, turn: "AgentRunner", text: str, status: str) -> tuple[str, dict, Card | None]:
		"""A turn that ends early drops its held changes, and says so. One that completes
		lets the held changes speak for a missing reply, and ends on their card. Approved
		pages still to build wait for the card's answer, since a build turn that starts
		now would put the card out of reach."""
		metadata = self.reply_metadata(turn)
		if status == "complete" and self.build_page:
			metadata["buildPage"] = {**self.build_page, "built": bool(turn.applied_operations)}
		if not self.page_changes:
			return text, metadata, None
		if status != "complete":
			return text + self.page_changes.dropped_note(), metadata, None
		card = Card(
			self.page_changes.card_text(),
			{"kind": "page_changes", "payload": self.page_changes.payload(), "next_builds": self.next_builds},
		)
		return text or self.page_changes.reply(), metadata, card

	def reply_metadata(self, turn: "AgentRunner") -> dict:
		"""How the turn left the page, for the chat's next turn to tell what changed since,
		and the snapshot that Revert restores."""
		metadata = {"pageMarks": {self.page_id: self.saved_mark}} if self.tree else {}
		# Revert restores onto the open canvas, and a page built off screen isn't on it.
		# A chat goes on across pages, and a snapshot only restores onto its own. A failed
		# round's rollback takes the snapshot it made with it.
		if (
			self.revert_snapshot
			and not self.build_page
			and frappe.db.exists("Builder Snapshot", self.revert_snapshot)
		):
			metadata.update(revertSnapshot=self.revert_snapshot, pageId=self.page_id)
		if self.page_id and not self.open_page_id and not self.build_page:
			# the next turn off the editor starts with no page again, and is told of this one
			metadata["workingPage"] = page_row(self.page_id)
		return metadata

	def after_reply(self, turn: "AgentRunner") -> None:
		"""Without a card, this turn hands on the rest of the approved builds."""
		from builder.ai.api import queue_page_build

		if self.next_builds and not self.page_changes:
			# the next build takes over this turn's slot, so a busy site can't break the chain
			if queue_page_build(turn.session_id, self.next_builds, turn.user, turn.turn_ticket):
				turn.turn_ticket = None

	@property
	def saved_mark(self) -> str:
		"""How the page is saved now, as the mark the chat's next turn compares with."""
		from builder.ai import markup, page_writer

		return markup.page_mark(page_writer.load_page_root(self.page_id))

	def save_draft(self) -> None:
		"""Saved after every applied round, so a cancel or crash keeps the work done so far."""
		from builder.ai import page_writer

		if self.root:
			page_writer.save_draft_blocks(self.page_id, self.root)
