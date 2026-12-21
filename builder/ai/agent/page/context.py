"""What the model reads about the page a turn works on."""

from typing import TYPE_CHECKING

import frappe

from builder.ai import markup
from builder.ai.agent.context import ContextProvider
from builder.ai.agent.page_changes import page_row
from builder.ai.agent.selectors import block_label, find_block, walk_blocks
from builder.ai.session import AISession

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner
	from builder.ai.agent.page.workspace import PageWorkspace

# Skeletonising a page the model just wrote costs whole rounds re-reading its own
# work, so the threshold has to clear a real generated page: a full read is once
# per turn, behind a cache marker, and an outline is what a runaway page falls back to.
FULL_CONTEXT_LIMIT = 45_000

PAGE_PREAMBLE = "The open page in markup (@ref is each block's handle for edit_page):"

OUTLINE_PREAMBLE = (
	"This page is large, so it is shown as an OUTLINE: every block with its @ref, tag, "
	"classes and full text, styles omitted. read_page(ref=@x) shows a block's styles."
)


def render_page_context(
	root: dict | None, selected_block_ids: tuple | list = (), sets: dict | None = None
) -> str:
	"""A page's block tree as model-readable markup: the whole page with its style
	sets ($s1…, collected into `sets` so edits can reuse them), or past
	FULL_CONTEXT_LIMIT an outline plus the selected blocks in full."""
	if root is None:
		return ""
	refs = markup.short_refs(root)
	found: dict = {}
	full = markup.dump_block(root, refs=refs, sets=found)
	if len(full) <= FULL_CONTEXT_LIMIT:
		if sets is not None:
			sets.update(found)
		context = f"{PAGE_PREAMBLE}\n{full}"
	else:
		outline = markup.dump_block(root, refs=refs, styles=False)
		selected = render_selected_context(root, selected_block_ids, include_components=False)
		context = "\n\n".join(part for part in (OUTLINE_PREAMBLE, outline, selected) if part)
	# THIS page's component contracts: without them an instance advertises nothing
	# (declared props were unreachable from the open page).
	from builder.ai.agent.tools.query import render_components

	if contract := render_components(root, on_open_page=True):
		return f"{context}\n\n{contract}"
	return context


def render_selected_context(
	root: dict | None, selected_block_ids: tuple | list, *, include_components: bool = True
) -> str:
	from builder.ai.agent.selectors import find_block
	from builder.ai.agent.tools.query import render_components

	refs = markup.short_refs(root) if root else {}
	parts = []
	for ref in selected_block_ids:
		block = find_block(root, ref) if root else None
		if block is None:
			continue
		detail = markup.dump_block(block, refs=refs, set_prefix=None)
		parts.append(f"Selected block @{refs.get(ref, ref)}:\n{detail}")
		if include_components and (contract := render_components(block, on_open_page=True)):
			parts.append(contract)
	return "\n\n".join(parts)


def render_selection(root: dict | None, blocks: list[dict]) -> str:
	"""Blocks the editor names, by the @refs the page markup gives them. A block added since the last save is
	not in the page yet."""
	refs = markup.short_refs(root) if root else {}
	return ", ".join(
		f"@{refs[block['id']]} ({block.get('label') or 'block'})"
		for block in blocks
		if block.get("id") in refs
	)


DASHBOARD_CONTEXT = (
	"No page is open: the user chats outside the editor, so there is no canvas and no "
	"selected block. read_page reads any page, and create_page proposes a new one. To change "
	"an existing page, open it with open_workspace('builder/page', <page>): every page tool then works on "
	"it as in the editor, generate_page for an empty page included. Its edits apply at once, and "
	"the user can revert the turn. Do not ask the user to open the page."
)

# A site whose first page Bob builds has no home page yet, so its address shows none of its pages, which a new user
# rarely knows. He says so once, on the turn that builds that page, as a next step they can take or leave.
HOME_PAGE_NUDGE = (
	"This is the site's first page, and the site has no home page yet, so its address (/) shows none of its pages. "
	"If this turn builds this page and it can be the site's front page (not a page the user named as an inner one, "
	"like About or Contact), end your summary with one short sentence: it shows at the site's address once it is "
	"the home page and published. Make <next>Make this my home page</next> your first next step. That is the whole "
	"nudge: no set_home_page card unless the user asks, and nothing about it on later turns."
)

PAGE_CHANGED = (
	"This page has changed outside this chat since your last turn on it. Where your earlier "
	"replies describe it differently, go by the page as it is now, and keep those changes "
	"unless asked."
)

# A chat goes on from any page, so a follow-up that names no page may mean the one the last turn
# worked on. Bob asks before he changes the wrong one.
PAGE_MOVED = (
	"Your last turn in this chat worked on {pages}, not on this one: the user has moved here "
	"since. If the request names no page and could be about another, ask which page before you "
	"change one."
)


class PageContext(ContextProvider):
	"""What the model reads about the turn's page: which page it is, whether it changed
	since this chat's last turn on it, and its block tree from the workspace. In a dashboard
	chat with no page yet, how to take one."""

	def __init__(self, workspace: "PageWorkspace"):
		self.workspace = workspace

	@property
	def page_id(self) -> str | None:
		return self.workspace.page_id

	def text(self, turn: "AgentRunner") -> str:
		if not self.page_id:
			return DASHBOARD_CONTEXT + self.last_page_text(turn)
		parts = (
			self.open_page_text(turn),
			self.moved_text(turn),
			self.selection_text(),
			self.changed_text(turn),
			self.tree_text(turn),
			self.home_page_text(turn),
		)
		return "\n\n".join(part for part in parts if part)

	def last_page_text(self, turn: "AgentRunner") -> str:
		"""A dashboard turn starts with no page, and a follow-up most often means the last ones."""
		pages = AISession.latest_reply_metadata(turn.session_id).get("workingPages") or []
		if not pages:
			return ""
		names = ", ".join(f"'{page['title']}' ({page['route']})" for page in pages)
		return (
			f" Last turn you worked on {names}. To go on, open one with "
			f"open_workspace('builder/page', '{pages[0]['page_id']}')."
		)

	def moved_text(self, turn: "AgentRunner") -> str:
		"""On the page open in the editor, when the chat's last turn worked on another page."""
		worked = list(AISession.latest_reply_metadata(turn.session_id).get("pageMarks") or {})
		if not worked or self.page_id in worked or self.workspace.off_screen:
			return ""
		titles = ", ".join(f"'{page_row(page_id)['title']}'" for page_id in worked)
		return PAGE_MOVED.format(pages=f"the page{'s' if len(worked) > 1 else ''} {titles}")

	def user_prompt_addon(self, turn: "AgentRunner") -> str:
		"""Attaching is a scoping act, not a hint — and labels ride along because a
		bare ref gives the model nothing to anchor the request's nouns to."""
		if not self.workspace.attached_block_ids:
			return ""
		root = self.workspace.root
		labelled = []
		for ref in self.workspace.attached_block_ids:
			block = find_block(root, ref) if root else None
			labelled.append(f"{ref} ({block_label(block)})" if block else ref)
		return (
			"ATTACHED BLOCKS — the user explicitly attached these blocks to this request: "
			f"{', '.join(labelled)}. They are the SUBJECT and SCOPE of the request: interpret "
			"it as being about them, and make your changes on or within them. Look at their "
			"current styles first (page context or read_page). Touch other blocks only when "
			"the request itself plainly requires it, and say so if you do."
		)

	def open_page_text(self, turn: "AgentRunner") -> str:
		"""The facts the agent cannot discover for itself: WHICH page the user has
		open, and the theme the editor shows it in. Everything else about the site is
		pulled on demand (run_python, read_page, query_records) — nothing is pre-baked
		into the context."""
		row = frappe.db.get_value(
			"Builder Page",
			self.page_id,
			["page_title", "route", "published", "staging", "published_at"],
			as_dict=True,
		)
		if not row:
			return ""
		state = "live" if row.published else "staging" if row.staging else "draft"
		route = "/" + (row.route or "").lstrip("/")
		if self.workspace.off_screen:
			return (
				f"Working page: '{row.page_title or self.page_id}', id {self.page_id}, route {route}, "
				f"{state}. {'A new page the user approved. ' if self.workspace.build_page else ''}"
				f"{self.chat_place()} where this chat is, so they follow your progress here, not on a "
				"canvas. Everything this turn applies to the working page except what names another page."
				f"{auto_publish_text(turn, row)}"
			)
		context = (
			f"Open page: '{row.page_title or self.page_id}' — id {self.page_id}, route {route}, {state}."
		)
		if self.workspace.canvas_theme:
			context += (
				f" The user is viewing it in {self.workspace.canvas_theme} mode in the editor, so what they "
				f"describe seeing is the {self.workspace.canvas_theme}-mode rendering."
			)
		return context + self.editor_text() + auto_publish_text(turn, row)

	def editor_text(self) -> str:
		"""What else the editor shows that only the user's browser knows."""
		workspace = self.workspace
		text = ""
		if workspace.breakpoint in ("tablet", "mobile"):
			text += f" They are editing the {workspace.breakpoint} layout."
		if workspace.route_variables:
			values = ", ".join(f"{key} = {value!r}" for key, value in workspace.route_variables.items())
			text += (
				f" The editor previews it with {values} in frappe.form_dict, so the record they see is the "
				"one those values load. preview_page and the test run of a data script use them too."
			)
		if fragment := workspace.editing_fragment:
			kind = "block template" if fragment.get("type") == "blockTemplate" else "component"
			text += (
				f" They have the {kind} '{fragment.get('name')}' (id {fragment.get('id')}) open on its own "
				"canvas, not the page: a block they point at may be in it, and page edits do not change it."
			)
		return text

	def selection_text(self) -> str:
		"""What the user has selected on the canvas. Unlike attached blocks, it does not limit the request."""
		if self.workspace.off_screen:
			return ""
		attached = set(self.workspace.attached_block_ids)
		selected = [block for block in self.workspace.selected_blocks if block.get("id") not in attached]
		if refs := render_selection(self.workspace.root, selected):
			return f"Selected on the canvas: {refs}."
		return ""

	def chat_place(self) -> str:
		"""Where the user is while the turn works on a page that is not on their canvas."""
		if not self.workspace.open_page_id:
			return "The user is outside the editor,"
		return f"They have '{page_row(self.workspace.open_page_id)['title']}' open in the editor,"

	def changed_text(self, turn: "AgentRunner") -> str:
		"""The replayed replies describe the page as this chat last left it; without this,
		a page changed since reads as one those replies still describe."""
		last_mark = AISession.page_mark(turn.session_id, self.page_id)
		if not last_mark or last_mark == markup.page_mark(self.workspace.root):
			return ""
		return PAGE_CHANGED

	def tree_text(self, turn: "AgentRunner") -> str:
		"""The open page rides in with the request: nearly every turn reads it first, and
		a read costs a whole round. An empty page brings the new-page skill instead; a
		page past the full-render limit only says where to read it."""
		root = self.workspace.root
		if not (root and root.get("children")):
			return "The open page is empty.\n\n" + self.workspace.new_page_skill(turn)
		context = render_page_context(root, self.workspace.focus_block_ids, self.workspace.style_sets)
		if any(block.get("extendedFromComponent") for block, _ in walk_blocks(root)):
			context += "\n\n" + turn.attach_skill("components", "This page embeds components")
		if context.startswith(PAGE_PREAMBLE):
			return f"{context}\n\nThis is the page as the turn starts; your edits apply live, and read_page re-reads it."
		return (
			f"The open page is large; read_page('{self.page_id}') returns its outline. Editor plugins "
			"can use the page API at runtime without reading this page's blocks.\n\n"
			+ render_selected_context(root, self.workspace.focus_block_ids)
		)

	def home_page_text(self, turn: "AgentRunner") -> str:
		"""The home-page nudge, on an empty open page that is the site's only page while no home page is set. It
		doesn't repeat: once built the page has content, and a second page means it is no longer the first."""
		root = self.workspace.root
		if self.workspace.off_screen or (root and root.get("children")):
			return ""
		if not turn.tools.get("set_home_page") or site_has_home_page():
			return ""
		if frappe.db.exists("Builder Page", {"is_template": 0, "name": ("!=", self.page_id)}):
			return ""
		return HOME_PAGE_NUDGE


def site_has_home_page() -> bool:
	# Builder's setting wins, and Frappe falls back to Website Settings' own
	return bool(
		frappe.db.get_single_value("Builder Settings", "home_page")
		or frappe.db.get_single_value("Website Settings", "home_page")
	)


def auto_publish_text(turn: "AgentRunner", page) -> str:
	"""What the user's auto-publish does with this turn's edits, so the reply doesn't ask them to publish."""
	from builder.ai import auto_publish

	if not auto_publish.is_on(turn.user):
		return ""
	if not (where := auto_publish.destination(page)):
		return " Auto-publish is on, but this page was taken offline, so its edits stay in the draft."
	place = "on staging" if where == "staging" else "live"
	return (
		f" The user's auto-publish is on: once this turn completes, its edits to this page go {place} "
		f"by themselves, so say they're {place}, never ask the user to publish, and don't call "
		"publish_page for it."
	)
