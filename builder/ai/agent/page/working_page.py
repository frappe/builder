"""One page a turn works on: its lock, its working tree, the state Revert restores, and the
ops it applied and mirrored to the page's editor. A turn can work on several (PageWorkspace)."""

from typing import TYPE_CHECKING

import frappe

from builder.ai import locks
from builder.ai.agent.edits import EditScript
from builder.ai.agent.page.summary import describe_changes
from builder.ai.agent.tree import WorkingTree
from builder.ai.agent.workspace import TurnBlocked
from builder.ai.session import page_home
from builder.ai.snapshots import save_revert_snapshot
from builder.builder.page_versions import get_page_state

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext


class WorkingPage:
	# The snapshot a change saves first: in a chat, the one the turn's Revert button restores.
	revert_label = "Before AI edit"
	revert_snapshot_type = "AI"

	def __init__(self, page_id: str):
		self.page_id = page_id
		# The authoritative working tree: context, query tools and block edits all read
		# or write it, so edits made this turn are visible to later rounds.
		self.tree: WorkingTree | None = None
		self.lock: tuple[str, str] | None = None
		# The page's state before the turn, and the snapshot doc of it once the turn
		# changes the page.
		self.pre_turn_state: dict | None = None
		self.revert_snapshot: str | None = None
		# The ops the turn applied to the page and mirrored to its editor.
		self.applied_operations: list[dict] = []

	@property
	def root(self) -> dict | None:
		return self.tree.root if self.tree else None

	@property
	def is_open(self) -> bool:
		return self.lock is not None

	def open(self, turn: "ToolContext", lock_ttl: int) -> None:
		"""Take the page lock for the rest of the turn, so two AI turns can't fight over
		one page, load the tree, and capture the state before any edit for Revert."""
		from builder.ai import page_writer

		key = locks.page_key(self.page_id)
		token = locks.acquire(key, lock_ttl)
		if token is None:
			raise TurnBlocked("Another AI request is still working on this page. Try again in a moment.")
		self.lock = (key, token)
		self.tree = WorkingTree(page_writer.load_page_root(self.page_id))
		self.pre_turn_state = get_page_state(self.page_id)

	def close(self) -> None:
		if self.lock:
			locks.release(*self.lock)
			self.lock = None

	def ensure_revert_snapshot(self) -> None:
		"""Snapshot the page's pre-turn state the first time the turn changes it, before
		the change lands, so even a cancelled multi-round edit stays revertable. One
		snapshot per page and turn, taken again if a rollback took it."""
		if self.pre_turn_state is None or self.has_revert_snapshot:
			return
		self.revert_snapshot = save_revert_snapshot(
			self.page_id, self.pre_turn_state, self.revert_label, self.revert_snapshot_type
		)
		if not self.revert_snapshot:
			# A snapshot that can't be saved isn't tried again on every change: on Postgres
			# its failure aborts the transaction, which would fail each of them too.
			self.pre_turn_state = None

	@property
	def has_revert_snapshot(self) -> bool:
		"""A rollback, a failed tool's savepoint or a failed turn's, takes the snapshot it made
		with it."""
		return bool(self.revert_snapshot and frappe.db.exists("Builder Snapshot", self.revert_snapshot))

	@property
	def is_changed(self) -> bool:
		return bool(self.applied_operations or self.has_revert_snapshot)

	def emit_to_canvas(self, turn: "ToolContext", suffix: str, **kwargs) -> None:
		"""Canvas events reach the editor of the page they change, whichever page the chat is on."""
		turn.events.emit(suffix, channel=page_home(self.page_id), page_id=self.page_id, **kwargs)

	def edit(self, turn: "ToolContext", script: str, style_sets: dict) -> str:
		"""Run an edit_page script on the tree, the source of truth. The block ops it
		compiled to and the tree accepted reach the canvas: a refused op never does."""
		self.ensure_revert_snapshot()
		content, accepted = EditScript(self.tree, style_sets).run(script)
		if accepted:
			turn.events.set_done_summary(describe_changes(accepted))
		self.publish(turn, accepted)
		return content

	def replace_blocks(self, turn: "ToolContext", blocks: dict) -> None:
		"""Point the tree and the canvas at a new block tree a tool wrote to the page."""
		from builder.ai import page_writer

		self.ensure_revert_snapshot()
		# childless component instances render as nothing, in the editor and published
		self.tree.root = page_writer.normalize_component_instances(blocks)
		self.publish(turn, [{"tool_name": "set_page_blocks", "args": {"blocks": self.tree.root}}])

	def mirror(self, turn: "ToolContext", tool_name: str, args: dict) -> None:
		"""Mirror a change the server already made, such as a script, so the editor's own
		lists and undo follow it. Flagged so the canvas does no database work."""
		op = {"tool_name": tool_name, "args": {**args, "server_applied": True}}
		self.applied_operations.append(op)
		self.emit_to_canvas(turn, "tool_batch", operations=[op])

	def publish(self, turn: "ToolContext", ops: list[dict]) -> None:
		"""Save the draft, so a cancel or crash keeps the work so far, then mirror applied ops
		to the canvas. Saved first: a tool that fails rolls back to its savepoint, which keeps
		the events waiting for the round's commit, so the canvas would get an unsaved edit."""
		if not ops:
			return
		self.save_draft()
		# after_commit: an op can name a doc this round created (a component extract), which
		# the canvas would fetch before the round's commit and cache as missing
		self.emit_to_canvas(turn, "tool_batch", operations=ops, after_commit=True)
		self.applied_operations.extend(ops)

	@property
	def saved_mark(self) -> str:
		"""How the page is saved now, as the mark the chat's next turn compares with."""
		from builder.ai import markup, page_writer

		return markup.page_mark(page_writer.load_page_root(self.page_id))

	def save_draft(self) -> None:
		"""Saved after every applied round, so a cancel or crash keeps the work done so far.
		A save that fails puts the tree back as last saved, so the failed change doesn't ride
		along with the next save."""
		from builder.ai import page_writer

		if not self.root:
			return
		frappe.db.savepoint("save_draft")
		try:
			page_writer.save_draft_blocks(self.page_id, self.root)
		except Exception:
			# a failed query aborts a Postgres transaction: nothing can be read until this rollback
			frappe.db.rollback(save_point="save_draft")
			self.tree = WorkingTree(page_writer.load_page_root(self.page_id))
			raise
