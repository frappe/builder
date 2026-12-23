"""The pages a turn works on, and what Bob does to them. Each open page has its lock, its working
tree and its Revert snapshot (WorkingPage). The editor's page opens with the turn; Bob opens others
with open_workspace("builder/page", ...). New pages, and settings for pages that aren't open, wait for the
user's OK on a card at the end of the turn (page_changes.py)."""

from typing import TYPE_CHECKING

import frappe

from builder.ai.agent.page.summary import describe_changes
from builder.ai.agent.page.working_page import WorkingPage
from builder.ai.agent.page_changes import PageChanges, page_row
from builder.ai.agent.tree import WorkingTree
from builder.ai.agent.workspace import AgentWorkspace, Card, TurnBlocked

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.registry import ToolContext
	from builder.ai.screen import ScreenContext


HELD_CARD = (
	"FAILED: this turn prepared changes to other pages, and the card asking the user to "
	"confirm them only appears when the turn ends normally. Finish with your reply now; "
	"ask anything else on your next turn."
)

# Each open page holds a lock and adds its outline to the context.
MAX_OPEN_PAGES = 5

# The `page` argument of every tool that changes an open page. PageWorkspace.select resolves it.
PAGE_ARG = {
	"type": "string",
	"description": "Which open page: its id, route or title. Leave it out while one page is open.",
}


class PageWorkspace(AgentWorkspace):
	name = "page"

	# The editor's, told by the page context. Every home takes them.
	screen_keys = ("selected_blocks", "canvas_theme", "breakpoint", "route_variables", "editing_fragment")

	NOT_OPEN = (
		"FAILED: this turn has no working page yet. Open one with open_workspace('builder/page', <page>) "
		"first, or propose a new page with create_page."
	)

	def __init__(
		self,
		screen_context: "ScreenContext",
		page_id: str | None = None,
		next_builds: list[dict] | None = None,
		attached_blocks: list[dict] | None = None,
	):
		super().__init__(screen_context)
		# The app whose plugin shows the screen, which tells it in words.
		self.screen_app = screen_context.app
		# The blocks the user attached to the message, which it is about.
		self.attached_block_ids: list[str] = [block["id"] for block in attached_blocks or []]
		# The editor's part of the screen, which the page context tells in its own words.
		self.selected_blocks: list[dict] = screen_context.values.get("selected_blocks") or []
		theme = screen_context.values.get("canvas_theme")
		self.canvas_theme = theme if theme in ("light", "dark") else None
		breakpoint = screen_context.values.get("breakpoint")
		self.breakpoint = breakpoint if breakpoint in ("desktop", "tablet", "mobile") else None
		# The editor's preview values for the open page's route, kept only in the user's browser.
		route_variables = screen_context.values.get("route_variables")
		self.route_variables: dict = route_variables if isinstance(route_variables, dict) else {}
		# The component or block template open on its own canvas instead of the page.
		fragment = screen_context.values.get("editing_fragment")
		self.editing_fragment: dict | None = fragment if isinstance(fragment, dict) else None
		# Style sets the model was shown this turn ($s1 on the open page, $a1… on
		# references), so an edit script can spread them by name.
		self.style_sets: dict[str, dict] = {}
		# Capped, so a screenshot loop or a reference sweep can't run up cost or context.
		self.preview_count = 0
		self.image_views = 0
		self.page_read_count = 0
		# A page generated this turn that no preview has looked at yet, and the lines of
		# it that did not parse.
		self.unreviewed_build = False
		self.generation_errors: list[str] = []
		# For the generation step, as a brief loses them: every photo search_images found,
		# and the layout of every reference page read this turn.
		self.found_images: list[dict] = []
		self.reference_reads: list[str] = []
		# Set by a complete reply: only then does close hand on the approved builds.
		self.is_complete = False
		# What the reply tells the user when auto-publish couldn't put a finished edit live.
		self.publish_failures: list[str] = []
		# The page open in the user's editor, or None for a chat at another home. The turn
		# starts on it, unless it builds a page the user approved.
		self.open_page_id = screen_context.page_id
		first_page = page_id or self.open_page_id
		# The page an off-screen turn builds: every event names it, so the chat can show the
		# whole turn as one line about that page.
		self.build_page = page_row(page_id) if page_id and page_id != self.open_page_id else None
		# New pages go in the folder of the page open in the editor.
		folder = (
			frappe.db.get_value("Builder Page", self.open_page_id, "project_folder")
			if self.open_page_id
			else ""
		)
		self.page_changes = PageChanges(folder)
		# New pages the user approved that are still to build, one turn each.
		self.next_builds = next_builds or []
		# The pages this turn works on, in the order it opened them, and the one the page
		# tools work on when a call names none: the last opened or named.
		self.pages: dict[str, WorkingPage] = {}
		self.page: WorkingPage | None = None
		if first_page:
			self.page = self.pages[first_page] = WorkingPage(first_page)

	@property
	def is_open(self) -> bool:
		return any(page.is_open for page in self.pages.values())

	@property
	def page_id(self) -> str | None:
		return self.page.page_id if self.page else None

	@property
	def tree(self) -> WorkingTree | None:
		return self.page.tree if self.page else None

	@tree.setter
	def tree(self, tree: WorkingTree) -> None:
		self.page.tree = tree

	@property
	def root(self) -> dict | None:
		return self.page.root if self.page else None

	@property
	def applied_operations(self) -> list[dict]:
		return [op for page in self.pages.values() for op in page.applied_operations]

	@property
	def focus_block_ids(self) -> list[str]:
		"""The blocks a page too large to show whole shows in full: the attached ones, then the selected ones."""
		return list(
			dict.fromkeys([*self.attached_block_ids, *(block["id"] for block in self.selected_blocks)])
		)

	def get_route_variables(self, page_id: str) -> dict:
		"""The editor's preview values when page_id is the page open there: renders and test runs of its
		scripts then see the record the user sees."""
		return self.route_variables if page_id == self.open_page_id else {}

	@property
	def off_screen(self) -> bool:
		return self.page_id != self.open_page_id

	@property
	def context_providers(self) -> tuple:
		from builder.ai.agent.context import AppScreenContext
		from builder.ai.agent.page.context import PageContext

		if not self.screen_app:
			return (PageContext(self),)
		return (AppScreenContext(self.screen_app, self.screen_context.values), PageContext(self))

	@property
	def event_tags(self) -> dict:
		tags = {"page_id": self.open_page_id} if self.open_page_id else {}
		return {**tags, "build_page": self.build_page} if self.build_page else tags

	def open(self, turn: "AgentRunner") -> None:
		# not super().open: a turn with no page is not open
		turn.events.tags.update(self.event_tags)
		if self.page:
			self.page.open(turn.tool_context)

	def take(self, turn: "ToolContext", target: str | None) -> str:
		"""Open a page for this turn, named by id, route, title or URL, and return what Bob
		reads about it. The page tools work on it until a call names another open page."""
		from builder.ai.agent.tools.query import resolve_page_reference

		page_id, why = resolve_page_reference(str(target or ""))
		if not page_id:
			return f"FAILED: {why}."
		if not frappe.has_permission("Builder Page", "write", doc=page_id):
			return "FAILED: this user cannot edit that page. Tell them, and do what you can without it."
		if page := self.pages.get(page_id):
			self.page = page
			return f"'{page_row(page_id)['title']}' is already open. The page tools work on it now."
		if len(self.pages) >= MAX_OPEN_PAGES:
			return f"FAILED: a turn works on at most {MAX_OPEN_PAGES} pages. Finish these first."
		return self.open_page(turn, page_id)

	def open_page(self, turn: "ToolContext", page_id: str) -> str:
		from builder.ai.agent.context import GuideContext
		from builder.ai.agent.page.context import PageContext

		page = WorkingPage(page_id)
		try:
			page.open(turn)
		except TurnBlocked as blocked:
			return f"FAILED: {blocked}"
		self.page = self.pages[page_id] = page
		parts = (PageContext(self).text(turn), GuideContext(page_id).text(turn))
		return "\n\n".join(part for part in parts if part)

	def select(self, args: dict) -> str | None:
		"""Point the page tools at the page a call names, or at the only open page."""
		from builder.ai.agent.tools.query import resolve_page_reference

		open_pages = [page for page in self.pages.values() if page.is_open]
		if ref := str(args.get("page") or "").strip():
			page_id, why = resolve_page_reference(ref)
			if not (page := self.pages.get(page_id)) or not page.is_open:
				return f"FAILED: {why or 'that page is not open'}. Open it with open_workspace('builder/page', '{ref}') first."
			self.page = page
			return None
		if len(open_pages) > 1:
			titles = ", ".join(f"'{page_row(page.page_id)['title']}'" for page in open_pages)
			return f"FAILED: several pages are open ({titles}). Name one with `page`."
		self.page = open_pages[0]
		return None

	def new_page_skill(self, turn: "ToolContext") -> str:
		"""The build guide, when the working page is empty."""
		if not self.page_id or (self.root and self.root.get("children")):
			return ""
		return turn.attach_skill("new-page", "For building on this empty page")

	def close(self, turn: "AgentRunner") -> None:
		"""Free the pages, then hand on the rest of the approved builds when the turn
		completed without a card."""
		from builder.ai.api import queue_page_build

		for page in self.pages.values():
			page.close()
		if self.is_complete and self.next_builds and not self.page_changes:
			# the next build takes over this turn's slot, so a busy site can't break the chain
			if queue_page_build(turn.session_id, self.next_builds, turn.user, turn.turn_ticket):
				turn.turn_ticket = None

	def ensure_revert_snapshot(self) -> None:
		self.page.ensure_revert_snapshot()

	def emit_to_canvas(self, turn: "ToolContext", suffix: str, **kwargs) -> None:
		self.page.emit_to_canvas(turn, suffix, **kwargs)

	def edit(self, turn: "ToolContext", script: str) -> str:
		return self.page.edit(turn, script, self.style_sets)

	def replace_blocks(self, turn: "ToolContext", blocks: dict) -> None:
		self.page.replace_blocks(turn, blocks)

	def mirror(self, turn: "ToolContext", tool_name: str, args: dict) -> None:
		self.page.mirror(turn, tool_name, args)

	def publish(self, turn: "ToolContext", ops: list[dict]) -> None:
		self.page.publish(turn, ops)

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
		if published := self.publish_finished_edits(turn):
			metadata["autoPublished"] = next(reversed(published.values()))
			metadata["autoPublishedPages"] = list(published)
		if self.publish_failures:
			text = "\n\n".join([text, *self.publish_failures]).strip()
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
		# a turn that changed its pages and said nothing is told by its changes, with no model call
		changes = describe_changes(self.applied_operations) if self.applied_operations else ""
		return text or changes, metadata, None

	def publish_finished_edits(self, turn: "AgentRunner") -> dict[str, str]:
		"""With the user's auto-publish on, a finished turn puts each page it changed where it is
		served, live or staging. A turn cut short stays a draft until one finishes."""
		from builder.ai import auto_publish
		from builder.ai.agent.loop import UNFINISHED_NOTES
		from builder.ai.agent.tools.settings import emit_refetch

		changed = [page for page in self.pages.values() if page.is_changed]
		if not changed or turn.stop_reason in UNFINISHED_NOTES or not auto_publish.is_on(turn.user):
			return {}
		published = {}
		for page in changed:
			where, error = auto_publish.try_publish(page.page_id)
			if error:
				name = f"'{page_row(page.page_id)['title']}' is" if len(changed) > 1 else "It's"
				self.publish_failures.append(f"{name} saved as a draft: publishing it failed ({error}).")
			if where:
				published[page.page_id] = where
		if published:
			emit_refetch(turn.tool_context, "page")
		return published

	def reply_metadata(self, turn: "AgentRunner") -> dict:
		"""How the turn left its pages, for the chat's next turn to tell what changed since,
		and the snapshots that Revert restores."""
		opened = [page for page in self.pages.values() if page.tree]
		metadata = {"pageMarks": {page.page_id: page.saved_mark for page in opened}} if opened else {}
		# A page built off screen isn't on the user's canvas, so the turn's Revert leaves it out.
		snapshots = {
			page.page_id: page.revert_snapshot
			for page in self.pages.values()
			if page.has_revert_snapshot
			and not (self.build_page and page.page_id == self.build_page["page_id"])
		}
		if snapshots:
			metadata["revertSnapshots"] = snapshots
		if not self.open_page_id and not self.build_page and opened:
			# the next turn off the editor starts with no page again, and is told of these
			metadata["workingPages"] = [page_row(page.page_id) for page in opened]
		return metadata
