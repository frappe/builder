"""The page a turn works on and changes: its working tree, the page lock, the Revert
snapshot, and the client ops the model applies to it. Edits to other pages and new
pages wait for the user's OK on a card at the end of the turn (page_changes.py).
A chat at another home, such as the dashboard or a plugin's screen, starts with no page
and can take one to work on (take). A plugin's workspace subclasses this one to keep that."""

from typing import TYPE_CHECKING

import frappe

from builder.ai import locks
from builder.ai.agent.edits import EditScript
from builder.ai.agent.page.summary import describe_changes
from builder.ai.agent.page_changes import PageChanges, page_row
from builder.ai.agent.tree import WorkingTree
from builder.ai.agent.workspace import AgentWorkspace, Card, TurnBlocked
from builder.ai.session import page_home, page_of
from builder.ai.snapshots import save_revert_snapshot
from builder.builder.page_versions import get_page_state

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.registry import ToolContext


HELD_CARD = (
	"FAILED: this turn prepared changes to other pages, and the card asking the user to "
	"confirm them only appears when the turn ends normally. Finish with your reply now; "
	"ask anything else on your next turn."
)

# The tools that change the working page. A chat off the editor starts with none, so they
# wait for work_on_page. They stay in the schemas, which open the prompt the provider caches.
PAGE_CHANGING_TOOLS = (
	"generate_page",
	"edit_page",
	"set_page_script",
	"attach_page_script",
	"update_script",
	"detach_page_script",
)
NO_PAGE = (
	"FAILED: this turn has no working page yet. Take one with work_on_page first, or "
	"propose a new page with create_page."
)


class PageWorkspace(AgentWorkspace):
	# The editor's, told by the page context. A subclass adds its own and a provider that tells them.
	screen_keys = ("selected_blocks", "canvas_theme")

	def __init__(
		self,
		home: str,
		screen_context: dict | None = None,
		page_id: str | None = None,
		next_builds: list[dict] | None = None,
		attached_blocks: list[dict] | None = None,
	):
		super().__init__(home, screen_context)
		# The blocks the user attached to the message, which it is about.
		self.attached_block_ids: list[str] = [block["id"] for block in attached_blocks or []]
		# The editor's part of the screen, which the page context tells in its own words.
		self.selected_blocks: list[dict] = self.screen_context.get("selected_blocks") or []
		theme = self.screen_context.get("canvas_theme")
		self.canvas_theme = theme if theme in ("light", "dark") else None
		# Style sets the model was shown this turn ($s1 on the open page, $a1… on
		# references), so an edit script can spread them by name.
		self.style_sets: dict[str, dict] = {}
		# Capped, so a screenshot loop or a reference sweep can't run up cost or context.
		self.preview_count = 0
		self.reference_previews = 0
		self.image_views = 0
		self.page_read_count = 0
		# A page generated this turn that no preview has looked at yet, and the lines of
		# it that did not parse.
		self.unreviewed_build = False
		self.generation_errors: list[str] = []
		# Blocks edit_page changed the look of since the last look at the page, and whether
		# the turn took its one look at them before a reply.
		self.unseen: list[str] = []
		self.looked = False
		# For the generation step, as a brief loses them: every photo search_images found,
		# and the layout of every reference page read this turn.
		self.found_images: list[dict] = []
		self.reference_reads: list[str] = []
		# The ops the turn applied to the working page and mirrored to the canvas.
		self.applied_operations: list[dict] = []
		# Set by a complete reply: only then does close hand on the approved builds.
		self.is_complete = False
		# What the reply tells the user when auto-publish couldn't put the finished edit live.
		self.publish_failure = ""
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
		# The page's state before the turn, and the snapshot doc of it once the turn
		# changes the page.
		self.pre_turn_state: dict | None = None
		self.revert_snapshot: str | None = None
		# Client ops a server tool queued mid-handler (extract_component's new page tree).

	@property
	def focus_block_ids(self) -> list[str]:
		"""The blocks a page too large to show whole shows in full: the attached ones, then the selected ones."""
		return list(
			dict.fromkeys([*self.attached_block_ids, *(block["id"] for block in self.selected_blocks)])
		)

	@property
	def off_screen(self) -> bool:
		return self.page_id != self.open_page_id

	@property
	def context_providers(self) -> tuple:
		from builder.ai.agent.page.context import PageContext

		return (PageContext(self),)

	@property
	def event_tags(self) -> dict:
		tags = {"page_id": self.open_page_id} if self.open_page_id else {}
		return {**tags, "build_page": self.build_page} if self.build_page else tags

	def emit_to_canvas(self, turn: "ToolContext", suffix: str, **kwargs) -> None:
		"""Canvas events reach the editor of the page they change, which is not the chat's
		while Bob builds a page off screen: the user's canvas never shows it."""
		turn.events.emit(suffix, channel=page_home(self.page_id), page_id=self.page_id, **kwargs)

	@property
	def root(self) -> dict | None:
		return self.tree.root if self.tree else None

	def open(self, turn: "AgentRunner") -> None:
		turn.events.tags.update(self.event_tags)
		if not self.page_id:
			turn.tool_context.held_back.update(dict.fromkeys(PAGE_CHANGING_TOOLS, NO_PAGE))
		self.open_working_page(turn)

	def open_working_page(self, turn: "ToolContext") -> None:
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
		self.pre_turn_state = get_page_state(self.page_id)

	def new_page_skill(self, turn: "ToolContext") -> str:
		"""The build guide, when the working page is empty."""
		if not self.page_id or (self.root and self.root.get("children")):
			return ""
		return turn.attach_skill("new-page", "For building on this empty page")

	def take(self, turn: "ToolContext", page_id: str) -> str:
		"""Take a page as the working page of a turn off the editor, and return what the model
		reads about it. A turn keeps one Revert snapshot, so it takes one page."""
		from builder.ai.agent.context import GuideContext
		from builder.ai.agent.page.context import PageContext

		if self.page_id == page_id:
			return f"'{page_row(page_id)['title']}' is already this turn's working page."
		if self.page_id:
			return "FAILED: this turn has its working page. Finish there; the next turn can take another."
		self.page_id = page_id
		try:
			self.open_working_page(turn)
		except TurnBlocked as blocked:
			self.page_id = None
			return f"FAILED: {blocked}"
		# the page's own tools work from here on
		for name in PAGE_CHANGING_TOOLS:
			turn.held_back.pop(name, None)
		parts = (PageContext(self).text(turn), GuideContext(page_id).text(turn))
		return "\n\n".join(part for part in parts if part)

	def close(self, turn: "AgentRunner") -> None:
		"""Free the page, then hand on the rest of the approved builds when the turn
		completed without a card."""
		from builder.ai.api import queue_page_build

		if self.lock:
			locks.release(*self.lock)
			self.lock = None
		if self.is_complete and self.next_builds and not self.page_changes:
			# the next build takes over this turn's slot, so a busy site can't break the chain
			if queue_page_build(turn.session_id, self.next_builds, turn.user, turn.turn_ticket):
				turn.turn_ticket = None

	def ensure_revert_snapshot(self) -> None:
		"""Snapshot the page's pre-turn state the first time the turn changes it, before
		the change lands, so even a cancelled multi-round edit stays revertable. One
		snapshot per turn, taken again if a rollback took it."""
		if self.pre_turn_state is None or self.has_revert_snapshot:
			return
		self.revert_snapshot = save_revert_snapshot(self.page_id, self.pre_turn_state)
		if not self.revert_snapshot:
			# A snapshot that can't be saved isn't tried again on every change: on Postgres
			# its failure aborts the transaction, which would fail each of them too.
			self.pre_turn_state = None

	@property
	def has_revert_snapshot(self) -> bool:
		"""A rollback, a failed tool's savepoint or a failed turn's, takes the snapshot it made
		with it."""
		return bool(self.revert_snapshot and frappe.db.exists("Builder Snapshot", self.revert_snapshot))

	def edit(self, turn: "ToolContext", script: str) -> str:
		"""Run an edit_page script on the tree, the source of truth. The block ops it
		compiled to and the tree accepted reach the canvas: a refused op never does."""
		self.ensure_revert_snapshot()
		edit = EditScript(self.tree, self.style_sets)
		content, accepted = edit.run(script)
		if accepted:
			turn.events.set_done_summary(describe_changes(accepted))
		self.unseen = list(dict.fromkeys([*self.unseen, *edit.visual]))
		self.publish(turn, accepted)
		return content

	def look(self, turn: "ToolContext") -> str:
		"""Before a reply closes the turn on edits that changed how the page looks, the turn's one
		look at the blocks they changed: the note the model gets with the screenshots, or "" when
		the reply may close as it is."""
		from builder.ai.agent.page.look import EditLook
		from builder.ai.agent.tools.preview import MAX_PREVIEWS_PER_TURN
		from builder.ai.models import ModelRegistry

		if not self.unseen or self.looked or self.preview_count >= MAX_PREVIEWS_PER_TURN:
			return ""
		if not ModelRegistry.supports_vision(turn.loop_model):
			return ""
		self.looked = True
		note = EditLook(self, turn).take(self.unseen)
		if note:
			self.preview_count += 1
			self.unseen = []
		return note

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
		the events waiting for the round's commit, so the canvas would get an unsaved edit,
		and a draft the hosting app refuses raises here and never reaches the canvas."""
		if not ops:
			return
		self.save_draft()
		# after_commit: an op can name a doc this round created (a component extract), which
		# the canvas would fetch before the round's commit and cache as missing
		self.emit_to_canvas(turn, "tool_batch", operations=ops, after_commit=True)
		self.applied_operations.extend(ops)

	def hold_back_cards(self, turn: "ToolContext") -> None:
		"""Changes held for the user's OK end the turn on their own card, and only the chat's
		last message takes a click: the tools that end a turn on another card wait."""
		tools = turn.tools
		for name in tools.names():
			if tools.get(name).side == "terminal":
				turn.held_back[name] = HELD_CARD

	def reply(self, turn: "AgentRunner", text: str, status: str) -> tuple[str, dict, Card | None]:
		"""A turn that ends early drops its held changes, and says so. One that completes
		lets the held changes speak for a missing reply, and ends on their card. Approved
		pages still to build wait for the card's answer, since a build turn that starts
		now would put the card out of reach."""
		metadata = self.reply_metadata(turn)
		if status != "complete":
			if status == "cancelled" and self.applied_operations:
				text = "Stopped. Kept what was built so far."
			return text + (self.page_changes.dropped_note() if self.page_changes else ""), metadata, None
		self.is_complete = True
		if self.build_page:
			metadata["buildPage"] = {**self.build_page, "built": bool(self.applied_operations)}
		if where := self.publish_finished_edit(turn):
			metadata["autoPublished"] = where
		elif self.publish_failure:
			text = f"{text}\n\n{self.publish_failure}".strip()
		if self.page_changes:
			card = Card(
				self.page_changes.card_text(),
				{
					"kind": "page_changes",
					"payload": self.page_changes.payload(),
					"next_builds": self.next_builds,
				},
			)
			return text or self.page_changes.reply(), metadata, card
		# a turn that changed the page and said nothing is told by its changes, with no model call
		changes = describe_changes(self.applied_operations) if self.applied_operations else ""
		return text or changes, metadata, None

	def publish_finished_edit(self, turn: "AgentRunner") -> str | None:
		"""With the user's auto-publish on, a finished turn that changed its page puts the page
		where it is served, live or staging. A turn cut short stays a draft until one finishes."""
		from builder.ai import auto_publish
		from builder.ai.agent.loop import UNFINISHED_NOTES
		from builder.ai.agent.tools.settings import emit_refetch

		changed = self.applied_operations or self.has_revert_snapshot
		if not (self.page_id and changed) or turn.stop_reason in UNFINISHED_NOTES:
			return None
		if not auto_publish.is_on(turn.user):
			return None
		where, error = auto_publish.try_publish(self.page_id)
		if error:
			self.publish_failure = f"It's saved as a draft: publishing it failed ({error})."
		if where:
			emit_refetch(turn.tool_context, "page")
		return where

	def reply_metadata(self, turn: "AgentRunner") -> dict:
		"""How the turn left the page, for the chat's next turn to tell what changed since,
		and the snapshot that Revert restores."""
		metadata = {"pageMarks": {self.page_id: self.saved_mark}} if self.tree else {}
		# Revert restores onto the open canvas, and a page built off screen isn't on it.
		# A chat goes on across pages, and a snapshot only restores onto its own.
		if not self.build_page and self.has_revert_snapshot:
			metadata.update(revertSnapshot=self.revert_snapshot, pageId=self.page_id)
		if self.page_id and not self.open_page_id and not self.build_page:
			# the next turn off the editor starts with no page again, and is told of this one
			metadata["workingPage"] = page_row(self.page_id)
		return metadata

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
