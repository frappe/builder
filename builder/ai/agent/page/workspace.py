"""The page a turn works on and changes: its working tree, the page lock, the Revert
snapshot, and the client ops the model applies to it. Edits to other pages and new
pages wait for the user's OK on a card at the end of the turn (page_changes.py)."""

import time
from typing import TYPE_CHECKING

import frappe

from builder.ai import locks
from builder.ai.agent.edits import EditScript
from builder.ai.agent.page_changes import PageChanges, page_row
from builder.ai.agent.tree import WorkingTree
from builder.ai.agent.workspace import TurnBlocked, Workspace
from builder.ai.session import AISession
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


class PageWorkspace(Workspace):
	def __init__(self, page_id: str, open_page_id: str | None = None, next_builds: list[dict] | None = None):
		self.page_id = page_id
		# New pages go in the folder of the page open in the editor.
		folder = frappe.db.get_value("Builder Page", open_page_id or page_id, "project_folder")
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
	def root(self) -> dict | None:
		return self.tree.root if self.tree else None

	def open(self, turn: "AgentRunner") -> None:
		"""Take the page lock for the rest of the turn, so two AI turns can't fight over
		one page, load the tree, and capture the state before any edit for Revert."""
		from builder.ai import page_writer

		key = locks.page_key(self.page_id)
		token = locks.acquire(key, turn.effort.lock_ttl)
		if token is None:
			raise TurnBlocked("Another AI request is still working on this page. Try again in a moment.")
		self.lock = (key, token)
		self.tree = WorkingTree(page_writer.load_page_root(self.page_id))
		self.pending_state = capture_page_state(self.page_id)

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
			# after_commit: an op can reference a doc this round created (a component
			# extract). Mirrored early, the canvas fetches it before the checkpoint
			# commit lands and caches a Missing placeholder.
			turn.events.emit_to_page("tool_batch", operations=applied, after_commit=True)
			self.save_draft()
		return results, applied

	def is_held(self, op: dict) -> bool:
		"""An edit_page call that names another page. Its target is resolved once per call."""
		if "target" not in op:
			from builder.ai.agent.tools.query import resolve_page_reference

			ref = str(op["args"].get("page") or "").strip() if op["tool_name"] == "edit_page" else ""
			target = resolve_page_reference(ref) if ref else (self.page_id, "")
			op["target"] = None if target[0] == self.page_id else target
		return op["target"] is not None

	def hold(self, turn: "AgentRunner", op: dict) -> str:
		"""Check an edit to another page against it and hold it for the user's OK. The
		step names the page and what changes, since none of it shows on the canvas."""
		page_id, why = op["target"]
		if not page_id:
			return f"FAILED: {why}. Nothing was changed."
		title = page_row(page_id)["title"]
		step = turn.events.add_step(
			"tool", tool="edit_page", summary=f"Preparing changes to {title}", status="running"
		)
		started = time.monotonic()
		content, changes = self.page_changes.edit(page_id, op["args"].get("ops") or "", turn.style_sets)
		if "FAILED" in content:
			turn.tool_failures.append(f"edit_page({page_id}): {content}")
		summary = (
			f"Prepared for {title}: {'; '.join(changes)}" if changes else f"No changes landed on {title}"
		)
		turn.events.finish_step(step, started=started, summary=summary)
		return content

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
		turn.events.emit_to_page("tool_batch", operations=ops)
		self.save_draft()
		return ops

	def reply_text(self, turn: "AgentRunner", text: str, status: str) -> str:
		"""A turn that ends early drops its held changes, and says so. One that completes
		without a reply lets the held changes speak for it."""
		if not self.page_changes:
			return text
		if status != "complete":
			return text + self.page_changes.dropped_note()
		return text or self.page_changes.reply()

	def reply_metadata(self, turn: "AgentRunner") -> dict:
		"""How the turn left the page, for the chat's next turn to tell what changed since,
		and the snapshot that Revert restores."""
		metadata = {"pageMarks": {self.page_id: self.saved_mark}} if self.tree else {}
		# Revert restores onto the open canvas, and a page built off screen isn't on it.
		# A chat goes on across pages, and a snapshot only restores onto its own.
		if self.revert_snapshot and not turn.events.build_page:
			metadata.update(revertSnapshot=self.revert_snapshot, pageId=self.page_id)
		return metadata

	def after_reply(self, turn: "AgentRunner") -> None:
		"""The card comes after the reply, so it is the chat's last message: only that one
		takes a click. Approved pages still to build wait for its answer, since a build
		turn that starts now would put the card out of reach. Without a card, this turn
		hands on the rest of the builds."""
		from builder.ai.api import queue_page_build

		if self.page_changes:
			AISession.try_append_message(
				turn.session_id,
				"assistant",
				self.page_changes.card_text(),
				message_type="clarification",
				task_type="agent",
				metadata={
					"status": "pending_action",
					"kind": "page_changes",
					"payload": self.page_changes.payload(),
					"next_builds": self.next_builds,
				},
			)
		elif self.next_builds:
			queue_page_build(turn.session_id, self.next_builds, turn.user)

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
