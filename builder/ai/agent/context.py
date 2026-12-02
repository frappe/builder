"""The context a turn starts with. Each provider gives one part of the context message,
or "" when it has nothing for this turn."""

from typing import TYPE_CHECKING

import frappe

from builder.ai import markup
from builder.ai.agent.page_changes import page_row
from builder.ai.agent.selectors import walk_blocks
from builder.ai.session import AISession

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner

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


class ContextProvider:
	"""One part of a turn's context."""

	def text(self, turn: "AgentRunner") -> str:
		raise NotImplementedError


PAGE_CHANGED = (
	"This page has changed outside this chat since your last turn on it. Where your earlier "
	"replies describe it differently, go by the page as it is now, and keep those changes "
	"unless asked."
)


class PageContext(ContextProvider):
	"""The page a turn works on: which page it is, whether it changed since this chat's
	last turn on it, and its block tree."""

	def __init__(self, page_id: str):
		self.page_id = page_id

	def text(self, turn: "AgentRunner") -> str:
		parts = (self.open_page_text(turn), self.changed_text(turn), self.tree_text(turn))
		return "\n\n".join(part for part in parts if part)

	def open_page_text(self, turn: "AgentRunner") -> str:
		"""The facts the agent cannot discover for itself: WHICH page the user has
		open, and the theme the editor shows it in. Everything else about the site is
		pulled on demand (run_python, read_page, query_records) — nothing is pre-baked
		into the context."""
		row = frappe.db.get_value(
			"Builder Page", self.page_id, ["page_title", "route", "published", "staging"], as_dict=True
		)
		if not row:
			return ""
		state = "live" if row.published else "staging" if row.staging else "draft"
		route = "/" + (row.route or "").lstrip("/")
		if turn.off_screen:
			return (
				f"Working page: '{row.page_title or self.page_id}', id {self.page_id}, route {route}, "
				f"{state}. A new page the user approved. They have '{page_row(turn.open_page_id)['title']}' "
				"open in the editor, where this chat is, so they follow your progress here, not on a "
				"canvas. Everything this turn applies to the working page unless edit_page names another."
			)
		context = (
			f"Open page: '{row.page_title or self.page_id}' — id {self.page_id}, route {route}, {state}."
		)
		if turn.canvas_theme:
			context += (
				f" The user is viewing it in {turn.canvas_theme} mode in the editor, so what they "
				f"describe seeing is the {turn.canvas_theme}-mode rendering."
			)
		return context

	def changed_text(self, turn: "AgentRunner") -> str:
		"""The replayed replies describe the page as this chat last left it; without this,
		a page changed since reads as one those replies still describe."""
		last_mark = AISession.page_mark(turn.session_id, self.page_id)
		if not last_mark or last_mark == markup.page_mark(turn.page_root()):
			return ""
		return PAGE_CHANGED

	def tree_text(self, turn: "AgentRunner") -> str:
		"""The open page rides in with the request: nearly every turn reads it first, and
		a read costs a whole round. An empty page brings the new-page skill instead; a
		page past the full-render limit only says where to read it."""
		root = turn.page_root()
		if not (root and root.get("children")):
			return "The open page is empty.\n\n" + turn.build_skill_context()
		context = render_page_context(root, turn.selected_block_ids, turn.style_sets)
		if any(block.get("extendedFromComponent") for block, _ in walk_blocks(root)):
			context += "\n\n" + turn.attach_skill("components", "This page embeds components")
		if context.startswith(PAGE_PREAMBLE):
			return f"{context}\n\nThis is the page as the turn starts; your edits apply live, and read_page re-reads it."
		return (
			f"The open page is large; read_page('{self.page_id}') returns its outline. Editor plugins "
			"can use the page API at runtime without reading this page's blocks.\n\n"
			+ render_selected_context(root, turn.selected_block_ids)
		)


class AgentContext(ContextProvider):
	def text(self, turn: "AgentRunner") -> str:
		"""Instructions installed apps give for the open page, through the builder_agent_context hook."""
		if not turn.page_id:
			return ""
		texts = (
			frappe.get_attr(method)(turn.page_id) for method in frappe.get_hooks("builder_agent_context")
		)
		return "\n\n".join(text for text in texts if text)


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


# Every turn has these. A turn on a page puts its PageContext before them.
CONTEXT_PROVIDERS = (AgentContext(), MemoryContext(), PluginsContext())
