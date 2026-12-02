"""The single agentic loop for Builder AI.

`AgentRunner` holds the per-request state, builds the message list, and drives
one tool-calling loop until the model stops requesting tools. Tool *behaviour*
lives in the registry; this file only orchestrates.

The server is authoritative for every turn: the page is loaded from the DB into
a mutating `WorkingTree`, ops are applied there first and persisted after each
round, and the accepted ops are mirrored to the editor canvas (which is a live
VIEW, not a second source of truth). Ops the tree rejects are never emitted, so
canvas and server can't diverge.

Realtime event contract (consumed by the frontend). Every event name is
suffixed with the CHANNEL — the page id for the in-editor chat, or the session
id when page-less (dashboard chat + sub-agents), e.g. `ai_chat_stream_<channel>`:

    ai_chat_progress       {message}
    ai_chat_stream         {chunk, kind?, replace?}  kind="page_blocks" {blocks} → live
                                            canvas preview frame of a page still being
                                            generated; kind="reasoning" → append to the
                                            open thinking step; absent → append to the
                                            live answer text. replace=True means this
                                            chunk REPLACES the live answer (a guard
                                            rewrote it, or a retry is re-sending).
    ai_chat_tool_batch     {operations: [{tool_name, args}]}
                           (generate_page args carry the expanded {blocks, data_script};
                           add_block args carry block_json; the canvas applies those
                           verbatim so both sides share block ids). Sent after the
                           commit that saves them, so an editor that reloads the draft
                           and then gets the ops converges (they are idempotent). Only
                           load_plugin goes at once: write_plugin waits on its report.
    ai_chat_step           {id, kind: "thinking"|"tool"|"text", status: "running"|"done",
                            summary?, text?, ms?, tool?}
                           One entry of the turn's timeline; the same id is emitted
                           twice (running then done), so upsert by id. A "text" step
                           commits the narration the client has been streaming live
                           and tells it to clear the live buffer for the next round.
    ai_chat_clarify        {question, ui: [element]}   generic card the agent
                           composed (present_ui); renderer skips unknown element
                           kinds. Confirm-gated actions add {pending_action}.
    ai_chat_complete       {message}
    ai_chat_error          {message}

All events also carry {page_id}. Clarify messages are persisted+committed
before the event fires, so a session reload on receipt is race-free.
"""

import json
import logging
import re
import sys
import time

import frappe

from builder.ai import llm, locks, markup
from builder.ai.agent import next_steps
from builder.ai.agent.artifact import may_reach_web
from builder.ai.agent.edits import EditScript, composition_notes
from builder.ai.agent.page_changes import PageChanges, page_row
from builder.ai.agent.pending import PendingAction, request_confirmation
from builder.ai.agent.reach import reach_context
from builder.ai.agent.registry import ToolRegistry, build_default_registry
from builder.ai.agent.selectors import walk_blocks
from builder.ai.agent.tree import WorkingTree
from builder.ai.attachments import PLACING_NOTE, TurnImages
from builder.ai.block_codec import BlockCodec
from builder.ai.documents import TurnDocuments
from builder.ai.models import ModelRegistry
from builder.ai.prompts import Prompts
from builder.ai.session import AISession
from builder.ai.site_key import cache_write_tokens, redacted_traceback
from builder.ai.skills import Skills
from builder.ai.snapshots import capture_page_state, save_revert_snapshot
from builder.ai.stock_look import LOCAL_FACES
from builder.ai.turn_state import Heartbeat, TurnState
from builder.ai.turns import TurnQueue

logger = frappe.logger("builder.ai.agent.loop")
logger.setLevel(logging.INFO)

# One turn may span several rounds: server-tool reads, plus a model that applies a
# page-wide change in batches across rounds. High enough to finish a big multi-block
# fix (a "fix everything" can drip a few edits per round on weaker models), bounded so
# a runaway loop can't spin. When the cap IS hit the turn ends with a "continue" hint.
MAX_ROUNDS = 40
EVENT_PREFIX = "ai_chat"
# The events that end a turn for the chat: it waits for one of them before it takes the next prompt.
TERMINAL_EVENTS = frozenset({"complete", "error", "clarify"})

# A step can spend its whole max_tokens thinking, drafting the edit it never gets to
# call. Ending the turn there leaves an empty reply, so the model is told to act.
OUT_OF_ROOM_NUDGES = 2
OUT_OF_ROOM_NUDGE = (
	"Your last step ran out of output room while thinking, before it called a tool. "
	"Act now: keep the planning short and make the change in smaller edits, a section at a time."
)

# A streaming round is retried on transient failure (litellm can't fall back mid-stream).
# Backoff is STREAM_BACKOFF_BASE * 2**attempt → ~1s, 2s before the final give-up.
STREAM_MAX_ATTEMPTS = 3
STREAM_BACKOFF_BASE = 1.0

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

# Script tools ALWAYS apply through their server handlers, editor sessions included.
# Applying them in the browser (frappe.client.insert from toolDispatch) lost scripts
# silently — two parallel attaches in one round raced and .catch(() => null) ate the
# failure; a page then published with its reveal CSS but not the JS that fires it.
# The server apply is atomic and verified; the canvas just mirrors the result.
SCRIPT_TWIN_TOOLS = frozenset(
	{"set_page_script", "attach_page_script", "update_script", "detach_page_script"}
)
# What WorkingTree.apply knows: the block ops an edit_page script compiles to, and the page script ops
# it checks. A name outside these and the registry is a tool the model made up.
TREE_OPS = frozenset(
	{
		"update_block",
		"update_blocks",
		"remove_block",
		"move_block",
		"add_block",
		"set_page_script",
		"update_script",
	}
)


# name, = or :, an opening quote (JSON-escaped in dumped args), then the value
SECRET_RE = re.compile(
	r"""(?i)\b(api[_-]?key|api[_-]?secret|client[_-]?secret|secret|password|passwd|"""
	r"""access[_-]?token|auth[_-]?token|authorization)(\\?["']?\s*[:=]\s*\\?["'])([^"'\\]{4,})"""
)


def redact_secrets(text: str) -> str:
	return SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)


class CancelledError(Exception):
	"""Raised inside the stream loops when the user cancels the turn."""


class NotesSentNow(Exception):
	"""Raised inside a model step when the user sends their notes now: the step is
	dropped and run again with the notes read in."""


# Skeletonising a page the model just wrote costs whole rounds re-reading its own
# work, so the threshold has to clear a real generated page: a full read is once
# per turn, behind a cache marker, and an outline is what a runaway page falls back to.
FULL_CONTEXT_LIMIT = 45_000

# Tools that already surface as their own card in the chat (clarify question, plan,
# task group) — no activity line for them.
ACTIVITY_SILENT = frozenset({"present_ui"})

# Server tools that only READ. Everything else that runs server-side (settings, theme,
# data scripts, page creation, generation…) mutates real state — the no-op-claim guards
# must count that as backing for an action claim, or a purely-server-tool turn (the
# dashboard's normal mode) gets its truthful summary replaced with "I didn't apply it".
READ_ONLY_SERVER_TOOLS = frozenset(
	{
		"read_page",
		"run_python",
		"read_url",
		"research",
		"get_document",
		"query_records",
		"list_doctypes",
		"get_doctype_schema",
		"get_page_scripts",
		"preview_page",
		"read_plugin",
		"read_editor_source",
		"read_skill",
	}
)

# --- prompt-cache breakpoints (Claude via OpenRouter; stripped elsewhere) ------
# Ported from the agent-v2 rewrite, where this scheme measured ~90% cache reads
# on real multi-round builds (~80% input-cost cut). The system and end-of-history
# breakpoints hold the cross-turn prefix (prompt + tools + conversation); user
# turns are minutes apart, so the default 5-minute TTL would expire on exactly
# the entries the next turn re-matches — 1h costs 2x to write but breaks even by
# the third turn of a session.
SYSTEM_CACHE_CONTROL = {"type": "ephemeral", "ttl": "1h"}
TURN_CACHE_CONTROL = {"type": "ephemeral"}
# Anthropic allows at most 4 cache_control markers per request.
MAX_CACHE_MARKERS = 4
# Anthropic matches an existing cache entry only within ~20 content blocks
# behind a marker; long turns get a mid-turn anchor every this many messages so
# consecutive rounds always land inside the lookback window.
MID_TURN_MARKER_EVERY = 15


def marker_position(messages: list[dict], pos: int) -> int:
	"""The nearest position at or before `pos` whose message HAS content. A marker
	on a content-less assistant tool_calls message would materialize as an empty
	text block on the Claude path (see llm.patch_messages_for_provider), which
	Anthropic's API rejects."""
	while pos > 0 and not messages[pos].get("content"):
		pos -= 1
	return pos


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


# The DocTypes the agent reads to understand the site it's working in. These are
# Frappe's internal names — "Read Builder Token" means nothing to someone who just
# asked for a ramen page, so say what was actually looked at. A DocType that isn't
# here belongs to the user's own data, where the name IS the friendly word (Event,
# Product), so it passes through.
BUILDER_DOCTYPE_LABELS = {
	"Builder Token": "the design tokens",
	"Builder Component": "the components",
	"Builder Page": "the pages",
	"Builder Client Script": "the page scripts",
	"Builder Settings": "the site settings",
	"Builder Variable": "the variables",
}

# Plain-English name for each tool, for tools whose line needs no arguments. The
# derived fallback (tool_name.replace("_", " ")) leaks the vocabulary of the tool
# API — "Get doctype schema", "Seed sample data" — which is ours, not the user's.
# (while running, once done) — finish_step re-emits the step with the done voice.
TOOL_LABELS = {
	"generate_page": ("Building the page", "Built the page"),
	"preview_page": ("Checking how it looks", "Checked how it looks"),
	"search_images": ("Searching for photos", "Searched for photos"),
	"extract_component": ("Making a reusable component", "Made a reusable component"),
	"edit_component": ("Updating a shared component", "Updated a shared component"),
	"write_page_data_script": ("Connecting the page to data", "Connected the page to data"),
	"list_doctypes": ("Looking for existing data", "Looked for existing data"),
	"run_python": ("Looking up site data", "Looked up site data"),
	"read_url": ("Reading a web page", "Read a web page"),
	"research": ("Researching online", "Researched online"),
	"get_page_scripts": ("Reading the page scripts", "Read the page scripts"),
	"attach_page_script": ("Attaching a shared script", "Attached a shared script"),
	"set_page_settings": ("Updating page settings", "Updated page settings"),
	"remember": ("Saving a note for next time", "Saved a note for next time"),
	"seed_sample_data": ("Adding sample records", "Added sample records"),
	"create_doctype": ("Creating a place to store data", "Created a place to store data"),
	"connect_form": ("Connecting the form", "Connected the form"),
	"edit_global_settings": ("Updating site settings", "Updated site settings"),
	"set_home_page": ("Setting the home page", "Set the home page"),
	"read_plugin": ("Reading the editor plugins", "Read the editor plugins"),
	"read_editor_source": ("Reading the editor's code", "Read the editor's code"),
	"create_page": ("Proposing a new page", "Proposed a new page"),
}


def block_label(block: dict) -> str:
	return block.get("blockName") or f"<{block.get('element') or 'div'}>"


def readable_doctype(doctype: str | None) -> str:
	if not doctype:
		return "records"
	return BUILDER_DOCTYPE_LABELS.get(doctype) or f"{doctype} records"


def activity_summary(
	tool_name: str, args: dict, tree=None, done: bool = True, label: tuple[str, str] | None = None
) -> str:
	"""A short human line for the chat's timeline ("Read block: Hero"). Written for
	someone who asked for a web page, not someone who knows the tool API. The voice
	follows the step's status: running or done."""
	args = args or {}

	def resolved_label(ref: str | None) -> str:
		block = tree.resolve(ref) if (tree and ref) else None
		return block_label(block) if block else (ref or "")

	def voice(running: str, finished: str) -> str:
		return finished if done else running

	if pair := label or TOOL_LABELS.get(tool_name):
		return voice(*pair)
	if tool_name == "publish_page":
		count = len(args.get("pages") or [])
		return f"{voice('Publishing', 'Published')} {f'{count} pages' if count > 1 else 'the page'}"
	if tool_name == "create_page" and args.get("title"):
		return f"{voice('Proposing', 'Proposed')} a new page: {args['title']}"
	if tool_name == "read_skill" and args.get("name"):
		return f"{voice('Reading', 'Read')} skill: {args['name'].replace('-', ' ').capitalize()}"
	if tool_name == "read_page" and args.get("ref"):
		return f"{voice('Reading', 'Read')} block: {resolved_label(args.get('ref'))}"
	if tool_name == "read_page":
		title = args.get("page_id") and frappe.db.get_value("Builder Page", args["page_id"], "page_title")
		if title:
			return f"{voice('Reading', 'Read')} page: {title}"
		return voice("Reading another page", "Read another page")
	if tool_name == "set_design_token":
		# The tool's argument is token_name; reading `name` meant every token in the
		# chat read "Set theme variable" no matter which one it was.
		label = args.get("token_name") or args.get("id")
		if label:
			return f"{voice('Setting', 'Set')} token: {label}"
		return voice("Setting a theme variable", "Set theme variable")
	if tool_name == "set_page_script":
		return f"{voice('Adding', 'Added')} script: {args.get('name') or ''}".rstrip(": ")
	if tool_name == "update_script":
		return f"{voice('Updating', 'Updated')} script: {args.get('script_name') or ''}".rstrip(": ")
	if tool_name == "detach_page_script":
		return f"{voice('Removing', 'Removed')} script: {args.get('script_name') or ''}".rstrip(": ")
	if tool_name == "write_plugin":
		label = args.get("label") or args.get("name")
		return (
			f"{voice('Building', 'Built')} plugin: {label}"
			if label
			else voice("Building a plugin", "Built a plugin")
		)
	if tool_name == "get_doctype_schema":
		checking = voice("Checking", "Checked")
		return (
			f"{checking} the {args['doctype']} fields"
			if args.get("doctype")
			else f"{checking} the data fields"
		)
	if tool_name in ("get_document", "query_records"):
		return f"{voice('Reading', 'Read')} {readable_doctype(args.get('doctype'))}"
	return tool_name.replace("_", " ").capitalize()


class AgentRunner:
	def __init__(
		self,
		prompt: str,
		model: str,
		api_key: str,
		*,
		user: str | None = None,
		page_id: str | None = None,
		open_page_id: str | None = None,
		next_builds: list[dict] | None = None,
		session_id: str | None = None,
		selected_block_ids: list[str] | None = None,
		images: list[dict] | None = None,
		documents: list[dict] | None = None,
		canvas_theme: str | None = None,
		effort: str | None = None,
		registry: ToolRegistry | None = None,
		system_prompt: str | None = None,
		turn_ticket: str | None = None,
		inherit_revert: dict | None = None,
		skills: list[str] | None = None,
	):
		self.prompt = prompt
		# the site's slot for this turn (builder/ai/turns.py), until the job ends or hands it on
		self.turn_ticket = turn_ticket
		self.model = model
		self.api_key = api_key
		self.user = user or frappe.session.user
		# The page this turn works on, and the one open in the user's editor, where the
		# chat lives. They differ only while Bob builds a page the user approved.
		self.page_id = page_id
		self.open_page_id = open_page_id or page_id
		self.session_id = session_id
		# The realtime channel: the page the chat is attached to.
		self.channel = self.open_page_id or session_id
		# Edits to other pages and new pages, held for the user's OK at turn end.
		folder = frappe.db.get_value("Builder Page", self.open_page_id, "project_folder") if page_id else ""
		self.page_changes = PageChanges(folder)
		# New pages the user approved that are still to build, one turn each.
		self.next_builds = next_builds or []
		# Whether this turn hands them on (build_next_page), once it has let the session go.
		self.hands_on = False
		# The page an off-screen turn builds: every event names it, so the chat can
		# show the whole turn as one line about that page.
		self.build_page = page_row(page_id) if self.off_screen else None
		self.selected_block_ids = selected_block_ids or []
		self.images = TurnImages.from_payload(images)
		self.documents = TurnDocuments.from_payload(documents)
		self.canvas_theme = canvas_theme
		self.effort = llm.Effort(effort)
		self.registry = registry or build_default_registry()
		# Skills in context, including read_skill results; reset on every turn.
		self.attached_skills: set[str] = set()
		# Skills the turn before handed on: a turn after Apply gets the approved tool's.
		self.carried_skills = list(skills or [])
		self.round_skills: set[str] = set()
		# Tools that can't work for this user or model, set once the turn's model is known.
		self.unavailable_tools: frozenset[str] = frozenset()
		# The editor-URL prefix is site-configurable; resolve it so the links the
		# agent writes (e.g. to a page it built off-canvas) actually work here.
		self.system_prompt = (system_prompt or Prompts.AGENT_SYSTEM).replace(
			"{BUILDER_PATH}", frappe.conf.builder_path or "builder"
		)
		# The authoritative working tree — loaded from the DB by load_page in run().
		self.tree: WorkingTree | None = None
		# Page locks acquired this turn ((key, token) pairs, token-fenced);
		# released in run()'s finally.
		self.held_locks: list[tuple[str, str]] = []
		# Images a server tool wants shown to the model (e.g. a preview_page screenshot).
		# Drained after each round as a follow-up user message — OpenAI-shape tool
		# results can't reliably carry image parts through OpenRouter.
		self.pending_images: list[dict] = []
		# Every photo search_images turned up this turn, handed to the generation step
		# so the page can use any of them without the model retyping urls into a brief.
		self.found_images: list[dict] = []
		# Page-level geometry of every reference page read this turn (read_page stashes
		# it), handed to the generation step — a brief's prose loses the root layout.
		self.reference_reads: list[str] = []
		# The turn's timeline, streamed to the chat as ai_chat_step events and persisted
		# on the final message: what the model thought about, the tools it ran, and the
		# narration it wrote between rounds — in the order they happened.
		self.steps: list[dict] = []
		# step id -> monotonic start, so a step can be timed without the clock riding
		# along into the emitted event and the persisted metadata.
		self.step_starts: dict[int, float] = {}
		# step id -> the past-tense label finish_step swaps in (see begin_activity).
		self.step_done_summaries: dict[int, str] = {}
		# What the chat is currently showing as the live answer: the text streamed
		# since the last round was committed. finish_turn compares against it so a
		# summary already on screen isn't said twice.
		self.live_text = ""
		# The part of live_text streamed so far: it stops short of next-step tags.
		self.live_shown = ""
		# preview_page calls this turn — hard-capped so a screenshot loop can't run up cost.
		self.preview_count = 0
		self.image_views = 0
		# Cream grounds set_design_token turned back this turn; the same value again is deliberate.
		self.stock_grounds: set[str] = set()
		# read_page calls this turn — same idea, a reference sweep can't run up context.
		self.page_read_count = 0
		# A page generated this turn that no preview has looked at yet: a closing
		# `reply` waits until it has been (the self-review catches empty rows and
		# fonts that never loaded). generation_errors: lines the generator wrote that
		# did not parse.
		self.unreviewed_build = False
		self.generation_errors: list[str] = []
		# Style sets the model was shown this turn ($s1 on the open page, $a1… on
		# references), so an edit script can spread them by name.
		self.style_sets: dict[str, dict] = {}
		# Web tools this turn — bounded like every other read that costs context/latency.
		self.web_read_count = 0
		self.research_count = 0
		self.web_sources: list[dict] = []
		# Successful WRITE-side server-tool calls this turn (settings, scripts, data,
		# page creation…) — counts as real work for the no-op-claim guards.
		self.server_mutations = 0
		# Every client op the tree accepted this turn (block edits, scripts, generation).
		self.applied_operations: list[dict] = []
		# The round's calls as they run ({op, kind, result}; no result yet = not run), so a card
		# one of them raises can say what the others came to.
		self.round_calls: list[dict] = []
		# Revert bookkeeping: pending_state is the page's pre-turn state, not yet
		# snapshotted; revert_snapshot is its snapshot doc once the turn mutates.
		self.pending_state: dict | None = None
		self.revert_snapshot: str | None = None
		# The turn after a card: the card's snapshot, its revert_mark and page, to share while the
		# page is as the card left it (inherit_card_revert).
		self.inherit_revert = inherit_revert or {}
		# Per-turn debug trace (one entry per round) + why the turn ended. Persisted on
		# the assistant message so the agent debugger can explain what the model did and
		# why it stopped (e.g. "model_finished after 1 round, 2 tool calls").
		self.trace: list[dict] = []
		self.stop_reason = ""
		# Debug signals: how many tool-arg blobs needed json_repair, and the finish_reason
		# of each LLM call (="length" flags truncation — the usual cause of broken args).
		self.args_repaired = 0
		self.finish_reasons: list[str | None] = []
		self.out_of_room_nudges = 0
		# Client ops the WorkingTree rejected (bad ref, wrong parent, partial bulk miss).
		# Each is fed back to the model to self-correct; also logged and surfaced here so a
		# "why didn't my edit land" is traceable in the agent debugger, not just live logs.
		self.tool_failures: list[str] = []
		# How many streaming rounds had to be retried after a transient failure this turn.
		# Surfaced like args_repaired so a flaky provider shows up in the data, not as a
		# silent turn failure.
		self.stream_retries = 0
		# Client ops a server tool queued mid-call (extract_component rewriting the
		# page). Drained right after the handler returns — see drain_queued_ops.
		self.pending_client_ops: list[dict] = []
		# The generate_page step while it runs, for off-screen progress (show_build_progress).
		self.build_step: dict | None = None
		# The plugins write_plugin saved this turn, for the chat's plugin cards.
		self.plugins_written: list[str] = []
		# Tiered model selection: resolved in run() once we know the scenario.
		self.loop_model = self.model
		# Cache-breakpoint anchors, set by build_messages (see refresh_cache_markers).
		self.history_end_index = 0
		self.prompt_index = 0
		# Redis run-lock token for this session's turn (see AISession.start_run).
		self.run_token: str | None = None
		# Whether this turn has sent the chat one of TERMINAL_EVENTS.
		self.ended = False
		# This turn's record in the cache (builder/ai/turn_state.py), once it holds the session.
		self.turn_record: dict | None = None
		# Per-turn token tally, summed across every LLM call this turn (the loop's
		# tool-calling rounds + the generation stream). Surfaced in debug metadata and
		# logged so the selector/tiered-context changes can be measured against baseline.
		# `cached_tokens` is the cache-read slice of prompt_tokens, `cache_write_tokens`
		# the slice written to the cache; `per_call` keeps each call's split so a turn
		# can be read round by round.
		self.usage = {
			"prompt_tokens": 0,
			"completion_tokens": 0,
			"total_tokens": 0,
			"cached_tokens": 0,
			"cache_write_tokens": 0,
			"calls": 0,
			"per_call": [],
		}

	# --- cancellation -----------------------------------------------------

	def cancel_key(self) -> str | None:
		return f"builder_ai_cancel:{self.session_id}" if self.session_id else None

	def is_cancelled(self) -> bool:
		key = self.cancel_key()
		# use_local_cache=False is critical: the cancel is set by a DIFFERENT
		# web worker, and Frappe's per-request local cache would otherwise
		# pin the first (miss) result and never re-read Redis.
		return bool(frappe.cache.get_value(key, use_local_cache=False)) if key else False

	def clear_cancel_flag(self) -> None:
		if key := self.cancel_key():
			frappe.cache.delete_value(key)

	def stop_requested(self) -> Exception | None:
		"""A cancel ends the turn; notes sent now end only the step being streamed."""
		if self.is_cancelled():
			return CancelledError()
		if AISession.notes_wanted_now(self.session_id):
			return NotesSentNow()
		return None

	def interruptible_sleep(self, seconds: float) -> None:
		"""Sleep in small steps so a cancel during retry backoff is honored within ~0.25s
		instead of blocking the worker for the full delay."""
		waited = 0.0
		while waited < seconds:
			if self.is_cancelled():
				raise CancelledError
			step = min(0.25, seconds - waited)
			time.sleep(step)
			waited += step

	# --- realtime ---------------------------------------------------------

	def emit(self, suffix: str, *, after_commit: bool = False, page_id: str | None = None, **kwargs):
		# The channel is the page (in-editor chat) or, page-less, the session (dashboard
		# chat + sub-agent progress). Fixed at construction, see self.channel. A
		# canvas event names the page it changes instead (emit_to_page).
		#
		# after_commit=True for any event whose handler READS what this turn just wrote
		# (a reload, a refetch, the final transcript): frappe holds the emit until the
		# transaction lands and drops it on rollback, so the client can never fetch
		# state that doesn't exist yet. Live narration (stream/progress) emits at once.
		page_id = page_id or self.open_page_id
		event = f"{EVENT_PREFIX}_{suffix}"
		if channel := page_id or self.channel:
			event = f"{event}_{channel}"
		if self.build_page:
			kwargs["build_page"] = self.build_page
		if suffix in TERMINAL_EVENTS:
			self.ended = True
		frappe.publish_realtime(
			event,
			{"page_id": page_id, "session_id": self.session_id, **kwargs},
			user=self.user,
			after_commit=after_commit,
		)

	def emit_to_page(self, suffix: str, **kwargs):
		"""Canvas events reach the editor of the page they change, which is not the
		chat's while Bob builds a page off-screen: the user's canvas never shows it."""
		self.emit(suffix, page_id=self.page_id, **kwargs)

	@property
	def off_screen(self) -> bool:
		return bool(self.page_id and self.page_id != self.open_page_id)

	def ensure_revert_snapshot(self) -> None:
		"""Snapshot the page's pre-turn state the first time the turn mutates it —
		before the mutation lands, so even a cancelled multi-round edit stays
		revertable. One snapshot per turn."""
		if self.pending_state is None or not self.page_id:
			return
		state, self.pending_state = self.pending_state, None
		if snapshot := save_revert_snapshot(self.page_id, state):
			self.revert_snapshot = snapshot

	def inherit_card_revert(self) -> None:
		"""Share the card's snapshot when this turn carries on after one and the page is as the card
		left it: reverting this turn's reply cuts the chat back to the card turn's prompt, so its
		Revert has to undo that turn's edits too. Anything changed since (a form script Apply linked,
		the user's own edit) and the turn takes its own snapshot as usual."""
		from builder.ai.snapshots import revert_mark

		card = self.inherit_revert
		if not card.get("snapshot") or card.get("page_id") != self.page_id:
			return
		try:
			if card.get("mark") != revert_mark(self.page_id, self.page_root()):
				return
		except Exception:
			# best effort, before the turn's error handling: the turn snapshots for itself instead
			logger.warning("Could not check the card's revert mark", exc_info=True)
			return
		# pruning keeps only the newest few per page
		if frappe.db.exists("Builder Snapshot", card["snapshot"]):
			self.revert_snapshot, self.pending_state = card["snapshot"], None

	@staticmethod
	def cached_prompt_tokens(usage) -> int:
		"""The cache-read slice of prompt tokens, across provider shapes: OpenAI/litellm
		put it under prompt_tokens_details.cached_tokens; Anthropic exposes
		cache_read_input_tokens. 0 when the provider reports neither."""
		details = getattr(usage, "prompt_tokens_details", None)
		if details and (cached := getattr(details, "cached_tokens", None)):
			return cached
		return getattr(usage, "cache_read_input_tokens", 0) or 0

	def record_usage(self, chunk, model: str | None = None) -> None:
		"""Add a streamed chunk's usage to the per-turn tally. Only the final chunk of
		a stream (stream_options.include_usage) carries usage; the rest are None.
		`model` is unused now that only token counts are tallied; kept so callers can
		keep naming the model that produced the stream."""
		usage = getattr(chunk, "usage", None)
		if not usage:
			return
		prompt = getattr(usage, "prompt_tokens", 0) or 0
		completion = getattr(usage, "completion_tokens", 0) or 0
		total = getattr(usage, "total_tokens", 0) or 0
		cached = self.cached_prompt_tokens(usage)
		written, _ = cache_write_tokens(usage)
		self.usage["prompt_tokens"] += prompt
		self.usage["completion_tokens"] += completion
		self.usage["total_tokens"] += total
		self.usage["cached_tokens"] += cached
		self.usage["cache_write_tokens"] += written
		self.usage["calls"] += 1
		self.usage["per_call"].append(
			{"prompt": prompt, "completion": completion, "cached": cached, "written": written}
		)

	def record_round(self, round_index: int, tool_operations: list[dict], text: str) -> None:
		"""Append one round to the debug trace: which tools the model called (with
		truncated args) and any text it wrote. This is what the agent debugger reads to
		explain a turn — e.g. why it applied only N blocks."""
		self.trace.append(
			{
				"round": round_index,
				"tools": [
					{
						"name": op["tool_name"],
						"args": BlockCodec.truncate_for_log(
							redact_secrets(json.dumps(op.get("args", {}), ensure_ascii=False)), 300
						),
					}
					for op in tool_operations
				],
				"text": BlockCodec.truncate_for_log(text or "", 300),
			}
		)

	# --- message construction --------------------------------------------

	def build_page_context(self) -> str:
		return render_page_context(self.page_root(), self.selected_block_ids, self.style_sets)

	def build_initial_page_context(self) -> str:
		"""The open page rides in with the request: nearly every turn reads it first, and
		a read costs a whole round. An empty page brings the new-page skill instead; a
		page past the full-render limit only says where to read it."""
		if not self.page_id:
			return ""
		root = self.page_root()
		if not (root and root.get("children")):
			return "The open page is empty.\n\n" + self.build_skill_context()
		context = render_page_context(root, self.selected_block_ids, self.style_sets)
		if any(block.get("extendedFromComponent") for block, _ in walk_blocks(root)):
			context += "\n\n" + self.attach_skill("components", "This page embeds components")
		if context.startswith(PAGE_PREAMBLE):
			return f"{context}\n\nThis is the page as the turn starts; your edits apply live, and read_page re-reads it."
		return (
			f"The open page is large; read_page('{self.page_id}') returns its outline. Editor plugins "
			"can use the page API at runtime without reading this page's blocks.\n\n"
			+ render_selected_context(root, self.selected_block_ids)
		)

	def build_open_page_context(self) -> str:
		"""The facts the agent cannot discover for itself: WHICH page the user has
		open, and the theme the editor shows it in. Everything else about the site is
		pulled on demand (run_python, read_page, query_records) — nothing is pre-baked
		into the context."""
		if not self.page_id:
			return ""
		row = frappe.db.get_value(
			"Builder Page", self.page_id, ["page_title", "route", "published", "staging"], as_dict=True
		)
		if not row:
			return ""
		state = "live" if row.published else "staging" if row.staging else "draft"
		route = "/" + (row.route or "").lstrip("/")
		if self.off_screen:
			return (
				f"Working page: '{row.page_title or self.page_id}', id {self.page_id}, route {route}, "
				f"{state}. A new page the user approved. They have '{page_row(self.open_page_id)['title']}' "
				"open in the editor, where this chat is, so they follow your progress here, not on a "
				"canvas. Everything this turn applies to the working page unless edit_page names another."
			)
		context = (
			f"Open page: '{row.page_title or self.page_id}' — id {self.page_id}, route {route}, {state}."
		)
		if self.canvas_theme:
			context += (
				f" The user is viewing it in {self.canvas_theme} mode in the editor, so what they "
				f"describe seeing is the {self.canvas_theme}-mode rendering."
			)
		return context

	def build_changed_since_context(self) -> str:
		"""The replayed replies describe the page as this chat last left it; without this,
		a page changed since reads as one those replies still describe."""
		last = AISession.page_mark(self.session_id, self.page_id)
		if not last or last == markup.page_mark(self.page_root()):
			return ""
		return (
			"This page has changed outside this chat since your last turn on it. Where your earlier "
			"replies describe it differently, go by the page as it is now, and keep those changes "
			"unless asked."
		)

	def page_marks(self) -> dict:
		"""How this turn leaves its page, for the next turn to tell what changed since."""
		from builder.ai import page_writer

		if not (self.page_id and self.tree):
			return {}
		return {"pageMarks": {self.page_id: markup.page_mark(page_writer.load_page_root(self.page_id))}}

	def build_withheld_context(self) -> str:
		"""Bob's instructions name tools a hosting app may take away (builder_allowed_agent_tools), and his next
		steps turn into buttons the user sends as they are: without this he plans and offers work only
		the missing tools do, which then fails when the user takes him up on it."""
		if not (withheld := sorted(self.registry.withheld)):
			return ""
		context = (
			f"This site's host leaves you without these tools: {', '.join(withheld)}. Where your "
			"instructions name one, skip that step, or say in a sentence that it can't be done here. "
			"Never offer work only they can do, in a reply or as a next step."
		)
		# his asking rules count the pages an edit reaches, which only the withheld search tools can
		reach = reach_context(self.page_id, self.page_root(), withheld)
		context = "\n".join(part for part in (context, reach) if part)
		# a font change needs no skill, and the faces his instructions name load from Google Fonts
		return context if may_reach_web(self) else f"{context}\n{LOCAL_FACES}"

	def build_agent_context(self) -> str:
		"""Instructions installed apps give for the open page, through the builder_agent_context hook."""
		if not self.page_id:
			return ""
		texts = (
			frappe.get_attr(method)(self.page_id) for method in frappe.get_hooks("builder_agent_context")
		)
		return "\n\n".join(text for text in texts if text)

	def build_skill_context(self) -> str:
		"""Include the build guide when the model asks to inspect an empty page."""
		root = self.page_root()
		if not self.page_id or (root and root.get("children")):
			return ""
		return self.attach_skill("new-page", "For building on this empty page")

	def build_carried_skill_context(self) -> str:
		"""Skills reset every turn, so a turn that carries on from a card gets back the skills it
		needs: after Apply, the approved tool's (its next tools are offered at once, no read_skill
		round); answering the personal-site interview, which asks one card per turn, that skill."""
		attached = [
			self.attach_skill(name, f"This turn carries on after the user approved a {name} step")
			for name in self.carried_skills
		]
		skills = AISession.skills_behind_open_card(self.session_id)
		if "personal-site" in skills:
			# with the skills it was asked under: on a page with content, new-page isn't attached
			attached += [self.attach_skill(name, "This turn answers a personal-site card") for name in skills]
		return "\n\n".join(text for text in attached if text)

	def attach_skill(self, name: str, reason: str) -> str:
		"""A skill the open page's state calls for, put in context before the model asks."""
		if name in self.attached_skills:
			return ""
		self.attached_skills.add(name)
		guide = Skills.read(name, self.session_id, may_reach_web(self))
		return f"{reason}, here is the {name} skill in full; no read_skill needed this turn:\n\n{guide}"

	def require_skill(self, name: str) -> str | None:
		# A read alongside a write has not reached the model that authored that write.
		if name not in self.round_skills:
			return (
				f"FAILED: read_skill('{name}') before authoring this work, then retry in the next round "
				"using its guidance. Nothing was changed. Read it again on each continuation turn."
			)
		return None

	def build_memory_context(self) -> str:
		"""Facts the agent saved in past conversations (see tools/memory.py) — part of
		the cached context block, so remembering costs nothing per-round."""
		from builder.ai.agent.tools.memory import memory_context

		return memory_context()

	def build_plugins_context(self) -> str:
		"""History replays only the chat text, where a plugin shows by its label. Its id lets a
		change read_plugin it in the first round instead of listing every plugin first."""
		if plugins := AISession.plugins_written(self.session_id):
			return (
				f"Plugins you wrote in this conversation: {', '.join(plugins)}. To change one, read_plugin "
				"it by that name in the same round as read_skill('editor-plugin')."
			)
		return ""

	def build_messages(self) -> list[dict]:
		messages: list[dict] = [{"role": "system", "content": self.system_prompt}]

		# Prior conversation FIRST, as proper role-tagged turns: old turns replay
		# byte-stable from the session rows, so system + history stays a provider-
		# cache prefix hit ACROSS turns. The page context goes after — it changes
		# every turn and would otherwise invalidate everything behind it.
		messages.extend(
			AISession.build_context_messages_from_id(
				self.session_id,
				include_images=ModelRegistry.supports_vision(self.loop_model),
				prompt=self.prompt,
			)
		)
		self.history_end_index = len(messages) - 1

		# The page identity and selections stay useful across tasks. Load the full
		# tree on demand: this context is cached across rounds, but changed history
		# ahead of it generally prevents reuse across turns.
		blocks = [
			self.build_open_page_context(),
			self.build_changed_since_context(),
			self.build_withheld_context(),
			self.build_agent_context(),
			self.build_initial_page_context(),
			self.build_carried_skill_context(),
			self.build_memory_context(),
			self.build_plugins_context(),
		]
		context = "\n\n".join(block for block in blocks if block)
		if context:
			messages.append({"role": "user", "content": context})
			messages.append({"role": "assistant", "content": "Understood. I have the current context."})

		user_text = self.prompt
		if self.selected_block_ids:
			user_text += "\n\n" + self.attached_blocks_note()
		user_text += self.images.brief_note()
		if self.images.file_urls() or self.documents.file_urls():
			user_text += PLACING_NOTE
		# a document's text reaches every model; images only reach a vision one (api.run refuses the rest)
		if parts := self.documents.parts() + self.images.parts():
			messages.append({"role": "user", "content": [{"type": "text", "text": user_text}, *parts]})
		else:
			messages.append({"role": "user", "content": user_text})
		self.prompt_index = len(messages) - 1
		return messages

	def refresh_cache_markers(self, messages: list[dict]) -> None:
		"""Re-derive the prompt-cache breakpoints before every LLM round (Claude
		routes only benefit; llm.py strips the markers for other providers).
		Deterministic positions: the system prompt and the end of the replayed
		history (both 1h TTL — they are the prefix the NEXT turn re-matches, and
		user turns are minutes apart, so the 5m default would expire exactly on
		the entries that matter across turns), the current user prompt (the stable
		turn-start prefix), the newest message (caches this round's prefix for the
		next), and a mid-turn anchor every MID_TURN_MARKER_EVERY messages so a
		long turn's rounds stay inside Anthropic's cache-lookback window. Capped
		at 4 markers, oldest dropped first — their cache entries were already
		written by earlier rounds."""
		for m in messages:
			m.pop("cache_control", None)
			if isinstance(m.get("content"), list):
				for block in m["content"]:
					if isinstance(block, dict):
						block.pop("cache_control", None)
		last = marker_position(messages, len(messages) - 1)
		history_end = max(self.history_end_index, 0)
		positions = {0, history_end, self.prompt_index, last}
		span = len(messages) - 1 - self.prompt_index
		if span > MID_TURN_MARKER_EVERY + 3:
			anchor = self.prompt_index + MID_TURN_MARKER_EVERY * (span // MID_TURN_MARKER_EVERY)
			positions.add(marker_position(messages, min(anchor, last)))
		long_lived = {0, history_end}
		for pos in sorted(positions)[-MAX_CACHE_MARKERS:]:
			messages[pos]["cache_control"] = SYSTEM_CACHE_CONTROL if pos in long_lived else TURN_CACHE_CONTROL

	# --- LLM call ---------------------------------------------------------

	def call_tool_llm(self, messages: list[dict]) -> tuple[list[dict], str, list[dict]]:
		"""Stream one tool-calling round, retrying the WHOLE round on a transient stream
		failure (network drop, 429, 5xx, mid-stream reset). Safe because a round applies
		nothing until it returns — ops are emitted and `messages` mutated by the caller only
		after this returns, so a failed attempt leaves no partial state; we just re-issue the
		identical completion (the cached prefix makes the retry cheap). litellm can't fall
		back mid-stream (fallbacks are off while streaming), so this is the retry layer."""
		self.round_skills = self.attached_skills.copy()
		for attempt in range(STREAM_MAX_ATTEMPTS):
			try:
				return self.stream_tool_round(messages)
			except (CancelledError, NotesSentNow):
				raise
			except Exception as exc:
				if attempt == STREAM_MAX_ATTEMPTS - 1 or not llm.is_retryable(exc):
					raise
				self.stream_retries += 1
				backoff = STREAM_BACKOFF_BASE * (2**attempt)
				logger.warning(
					"Stream round failed (attempt %d/%d): %s — retrying in %.1fs",
					attempt + 1,
					STREAM_MAX_ATTEMPTS,
					exc,
					backoff,
				)
				self.interruptible_sleep(backoff)

	def stream_tool_round(self, messages: list[dict]) -> tuple[list[dict], str, list[dict]]:
		"""Stream one tool-calling completion. Returns (tool_operations,
		text_content, raw_tool_calls). Applies nothing (see call_tool_llm) —
		accumulates into locals only, so it is safe to re-run; the narration it
		emits is only ever shown, never state a retry could corrupt.

		Tool-call arguments are accumulated by index across chunks.
		`raw_tool_calls` reconstruct the assistant turn for a follow-up round.
		Large artifacts (e.g. a full page) are NOT streamed here — the model
		calls an artifact tool with a short brief, and the loop hands generation
		to that tool's generator, which streams the artifact as content.
		"""
		stream = llm.complete_with_tools(
			self.loop_model,
			messages,
			self.registry.schemas(self.round_skills, self.unavailable_tools),
			self.effort.params("agent"),
			api_key=self.api_key,
			stream=True,
			timeout=self.effort.stall_timeout,
			cache_key=self.session_id,
		)

		content_parts: list[str] = []
		# index -> {"id", "name", "args"}; preserves call order across chunks.
		acc: dict[int, dict] = {}
		finish_reason = None
		# The model is thinking until it emits its first output of any kind. Providers
		# that stream reasoning fill this step with it; the rest leave it holding just
		# the latency, which is still the honest answer to "what is it doing?".
		# A retry re-issues the identical completion, so whatever the failed attempt
		# streamed has to come off the screen first or the answer arrives doubled.
		if self.live_text:
			self.live_text = self.live_shown = ""
			self.emit("stream", chunk="", replace=True)
		thinking = self.add_step("thinking", status="running")
		thinking_since: float | None = time.monotonic()

		try:
			for chunk in stream:
				if stop := self.stop_requested():
					try:
						stream.close()
					except Exception:
						pass
					raise stop
				self.record_usage(chunk)
				# The final include_usage chunk carries usage but no choices.
				if not chunk.choices:
					continue
				if fr := chunk.choices[0].finish_reason:
					finish_reason = fr
				delta = chunk.choices[0].delta
				content = getattr(delta, "content", None)
				tool_calls = getattr(delta, "tool_calls", None)
				if reasoning := getattr(delta, "reasoning_content", None):
					thinking["text"] = (thinking.get("text") or "") + reasoning
					self.emit("stream", chunk=reasoning, kind="reasoning")
				if thinking_since is not None and (content or tool_calls):
					self.finish_step(thinking, started=thinking_since)
					thinking_since = None
				if content:
					content_parts.append(content)
					# Stream the model's words as it writes them. A round that turns out
					# to have called tools commits this as a narration step below; the
					# last round's text is the turn's answer and stays as the content.
					self.live_text += content
					self.stream_visible()
				for tc in tool_calls or []:
					idx = tc.index if tc.index is not None else 0
					entry = acc.setdefault(idx, {"id": None, "name": None, "args": ""})
					if tc.id:
						entry["id"] = tc.id
					fn = getattr(tc, "function", None)
					if fn and fn.name:
						entry["name"] = fn.name
					if fn and fn.arguments:
						entry["args"] += fn.arguments
		finally:
			# A cancel or a dropped stream must not leave the spinner running forever.
			if thinking_since is not None:
				self.finish_step(thinking, started=thinking_since)

		tool_operations: list[dict] = []
		raw_tool_calls: list[dict] = []
		for idx in sorted(acc):
			entry = acc[idx]
			if not entry["name"]:
				continue
			raw_arguments = entry["args"] or ""
			parsed, repaired = llm.loads_tolerant(raw_arguments)
			truncated_args = BlockCodec.truncate_for_log(raw_arguments, 2000)
			if parsed is None:
				# Even tolerant parsing failed — don't silently drop to {} with no trace
				# (that surfaces as an empty plan/edit). Log it loudly.
				args = {}
				logger.warning(
					"AI tool args UNPARSEABLE (tool=%s): %s",
					entry["name"],
					truncated_args,
				)
			else:
				args = parsed if isinstance(parsed, dict) else {}
				if repaired:
					self.args_repaired += 1
					logger.warning(
						"AI tool args recovered via json_repair (tool=%s): %s",
						entry["name"],
						truncated_args,
					)
			logger.info(
				"AI tool response: tool=%s, repaired=%s, raw_arguments=%s",
				entry["name"],
				repaired,
				truncated_args,
			)
			tool_operations.append({"tool_name": entry["name"], "args": args})
			raw_tool_calls.append(
				{
					"id": entry["id"],
					"type": "function",
					"function": {"name": entry["name"], "arguments": raw_arguments},
				}
			)

		content = "".join(content_parts)
		self.finish_reasons.append(finish_reason)
		# finish_reason="length" means the model hit max_tokens mid-output — the usual
		# cause of truncated/unparseable tool args. Surface it as the prime suspect.
		if finish_reason == "length":
			logger.warning("Agent LLM hit max_tokens (finish_reason=length) — tool args may be truncated")
		logger.info(
			"Agent LLM responded: tool_calls=%d, has_text=%s, finish_reason=%s",
			len(tool_operations),
			bool(content),
			finish_reason,
		)
		return tool_operations, content, raw_tool_calls

	def queue_client_op(self, op: dict) -> None:
		"""Called by a server tool mid-handler to emit a client op (extract_component
		queues the rewritten page tree here). Drained right after the handler."""
		self.pending_client_ops.append(op)

	def drain_queued_ops(self) -> list[dict]:
		"""Snapshot, sync the working tree, persist, and emit ops a server tool queued
		mid-handler (extract_component queues the rewritten page as set_page_blocks),
		so the canvas updates live and later tools see the tree they already changed."""
		from builder.ai import page_writer

		ops, self.pending_client_ops = self.pending_client_ops, []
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
		if self.page_id and self.tree and self.tree.root:
			page_writer.save_draft_blocks(self.page_id, self.tree.root)
		self.applied_operations.extend(ops)
		# after_commit, like every canvas op: an editor that reloads the draft must find these in it
		self.emit_to_page("tool_batch", operations=ops, after_commit=True)
		return ops

	def page_root(self) -> dict | None:
		"""The current page's root block — the authoritative working tree. Edits made
		this turn are visible to context rebuilds and the query tools, and refs stay
		valid across rounds."""
		return self.tree.root if self.tree else None

	def load_page(self, page_id: str) -> str:
		"""Load the turn's page into the working tree (context, query tools and block
		edits all read/write it), take the page lock for the rest of the turn so two
		AI turns can't fight over one page, and capture the pre-edit state so the turn
		stays revertable. Returns "" on success, or a FAILED reason."""
		from builder.ai import page_writer

		key = locks.page_key(page_id)
		token = locks.acquire(key, self.effort.lock_ttl)
		if token is None:
			return (
				f"FAILED: page {page_id} is being edited by another AI task right now. Try again in a moment."
			)
		self.held_locks.append((key, token))
		self.save_turn_record()
		self.tree = WorkingTree(page_writer.load_page_root(page_id))
		self.pending_state = capture_page_state(page_id)
		return ""

	def save_turn_record(self) -> None:
		"""Keep the turn's record current: its steps, for a chat opened or back mid-turn, and the
		page locks it holds, so the reap of a job that died frees them with the session. Once per
		step change, never per streamed chunk."""
		if self.turn_record is None:
			return
		self.turn_record["locks"] = self.held_locks
		TurnState.save(self.session_id, self.turn_record, self.effort.lock_ttl, steps=self.steps)

	# --- turn timeline ------------------------------------------------------

	def add_step(self, kind: str, **fields) -> dict:
		"""Append one timeline entry and stream it. Steps are upserted client-side by
		id, so a running step is finished by re-emitting the same entry."""
		step = {"id": len(self.steps), "kind": kind, **fields}
		self.steps.append(step)
		self.emit("step", **step)
		self.save_turn_record()
		return step

	def finish_step(self, step: dict | None, started: float | None = None, **fields) -> None:
		if step is None:
			return
		step["status"] = "done"
		if started is not None:
			step["ms"] = round((time.monotonic() - started) * 1000)
		step.update(fields)
		self.emit("step", **step)
		self.save_turn_record()

	def tool_steps(self) -> list[dict]:
		return [s for s in self.steps if s.get("kind") == "tool"]

	def timeline(self) -> list[dict]:
		"""The steps worth keeping on the message. Empty narration steps exist only to
		tell the client to drop what it streamed, and a thinking step with no reasoning
		behind it is not worth replaying — on reload it would read as a stall."""
		return [
			s
			for s in self.steps
			if (s.get("kind") == "tool")
			or (s.get("kind") == "text" and s.get("text"))
			or (s.get("kind") == "thinking" and s.get("text"))
		]

	def attached_blocks_note(self) -> str:
		"""Attaching is a scoping act, not a hint — and labels ride along because a
		bare ref gives the model nothing to anchor the request's nouns to."""
		from builder.ai.agent.selectors import find_block

		root = self.page_root()
		labelled = []
		for ref in self.selected_block_ids:
			block = find_block(root, ref) if root else None
			labelled.append(f"{ref} ({block_label(block)})" if block else ref)
		return (
			"ATTACHED BLOCKS — the user explicitly attached these blocks to this request: "
			f"{', '.join(labelled)}. They are the SUBJECT and SCOPE of the request: interpret "
			"it as being about them, and make your changes on or within them. Look at their "
			"current styles first (page context or read_page). Touch other blocks only when "
			"the request itself plainly requires it, and say so if you do."
		)

	def begin_activity(self, tool_name: str, args: dict) -> dict | None:
		if tool_name in ACTIVITY_SILENT:
			return None
		label = tool.label if (tool := self.registry.get(tool_name)) else None
		entry = self.add_step(
			"tool",
			tool=tool_name,
			summary=activity_summary(tool_name, args, self.tree, done=False, label=label),
			status="running",
		)
		self.step_starts[entry["id"]] = time.monotonic()
		# Resolved now, while args/tree still describe the call; finish_step swaps it in.
		self.step_done_summaries[entry["id"]] = activity_summary(tool_name, args, self.tree, label=label)
		return entry

	def end_activity(self, entry: dict | None) -> None:
		if entry is None:
			return
		self.finish_step(
			entry,
			started=self.step_starts.pop(entry["id"], None),
			summary=self.step_done_summaries.pop(entry["id"], entry.get("summary")),
		)

	@staticmethod
	def describe_operations(operations: list[dict]) -> str:
		"""A deterministic one-line summary of applied ops — used when the model
		didn't return its own summary text, so we avoid a second LLM round trip."""
		from collections import Counter

		counts = Counter(op.get("tool_name") for op in operations)

		def blk(n: int) -> str:
			return "block" if n == 1 else "blocks"

		parts: list[str] = []
		if n := counts.get("add_block"):
			parts.append(f"added {n} {blk(n)}")
		if n := counts.get("update_block"):
			parts.append(f"updated {n} {blk(n)}")
		if n := counts.get("remove_block"):
			parts.append(f"removed {n} {blk(n)}")
		if n := counts.get("move_block"):
			parts.append(f"moved {n} {blk(n)}")
		if counts.get("set_page_blocks"):
			parts.append("updated the page")
		if counts.get("set_page_script"):
			parts.append("added a script")
		if counts.get("update_script"):
			parts.append("updated a script")
		if counts.get("detach_page_script"):
			parts.append("removed a script")

		if not parts:
			n = len(operations)
			return f"Applied {n} change{'s' if n != 1 else ''} to the page"
		sentence = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
		# No trailing period: these render as timeline rows beside "Checked how it
		# looks" and friends, which carry none.
		return sentence[0].upper() + sentence[1:]

	# --- round execution ----------------------------------------------------

	def op_kind(self, op: dict) -> str:
		"""How the loop must handle one tool call: "artifact" (streamed generation),
		"terminal" (ends the turn), "server" (run the handler now), or "client"
		(apply to the working tree + mirror to the canvas). A client tool with a
		server twin (page scripts) always runs as a server op — see
		SCRIPT_TWIN_TOOLS. "withheld": a tool the hosting app took away, refused.
		"unavailable": a tool this user or model can't use. "unknown": a name no tool
		has, refused, so a made-up tool never reads as done."""
		if op["tool_name"] in self.registry.withheld:
			return "withheld"
		if op["tool_name"] in self.unavailable_tools:
			return "unavailable"
		if not self.registry.get(op["tool_name"]) and op["tool_name"] not in TREE_OPS:
			return "unknown"
		if self.other_page(op):
			return "other_page"
		tool = self.registry.get(op["tool_name"])
		if tool and tool.artifact:
			return "artifact"
		side = tool.side if tool else "client"
		if side == "client" and tool and tool.handler and op["tool_name"] in SCRIPT_TWIN_TOOLS:
			return "server"
		return side

	def other_page(self, op: dict) -> tuple[str | None, str] | None:
		"""(page id or None, why it didn't resolve) when an edit_page call names a page
		other than this turn's, None otherwise. Resolved once per call."""
		if "target" not in op:
			from builder.ai.agent.tools.query import resolve_page_reference

			ref = str(op["args"].get("page") or "").strip() if op["tool_name"] == "edit_page" else ""
			target = resolve_page_reference(ref) if ref else (self.page_id, "")
			op["target"] = None if target[0] == self.page_id else target
		return op["target"]

	def edit_other_page(self, op: dict) -> str:
		"""Check an edit to another page against it and hold it for the user's OK. The
		step names the page and what changes, since none of it shows on the canvas."""
		page_id, why = op["target"]
		if not page_id:
			return f"FAILED: {why}. Nothing was changed."
		title = page_row(page_id)["title"]
		step = self.add_step(
			"tool", tool="edit_page", summary=f"Preparing changes to {title}", status="running"
		)
		started = time.monotonic()
		content, changes = self.page_changes.edit(page_id, op["args"].get("ops") or "", self.style_sets)
		if "FAILED" in content:
			self.tool_failures.append(f"edit_page({page_id}): {content}")
		summary = (
			f"Prepared for {title}: {'; '.join(changes)}" if changes else f"No changes landed on {title}"
		)
		self.finish_step(step, started=started, summary=summary)
		return content

	def apply_client_ops(self, ops: list[dict]) -> tuple[dict[int, str], list[dict]]:
		"""Apply this round's client ops to the working tree, the source of truth,
		then mirror the ACCEPTED ones to the canvas and persist the draft. Rejected
		ops are never emitted, so the canvas can't apply an edit the server refused.
		An edit_page script expands into the internal block ops it compiled to.
		Returns (tool-result per op, accepted ops)."""
		results: dict[int, str] = {}
		applied: list[dict] = []
		for op in ops:
			if op["tool_name"] in SNAPSHOT_TOOLS:
				self.ensure_revert_snapshot()
			if op["tool_name"] == "edit_page":
				content, accepted = EditScript(self.tree, self.style_sets).run(op["args"].get("ops") or "")
			else:
				content = self.tree.apply(op["tool_name"], op["args"])
				accepted = [] if content.startswith("FAILED") else [op]
			results[id(op)] = content
			# A correction the model is now being asked to make: record + log it.
			if "FAILED" in content or "NOT FOUND" in content:
				self.tool_failures.append(f"{op['tool_name']}: {content}")
				logger.warning("Client op rejected — %s: %s", op["tool_name"], content)
			applied.extend(accepted)
		if applied:
			if self.page_id and self.tree.root:
				from builder.ai import page_writer

				# Persist after every applied round so a cancel/crash keeps the work
				# done so far (the same live-apply semantics the canvas shows). Saved
				# before it is mirrored: a draft the hosting app refuses raises here,
				# and never reaches the canvas.
				page_writer.save_draft_blocks(self.page_id, self.tree.root)
			self.applied_operations.extend(applied)
			# after_commit: an op can reference a doc this round created (a component
			# extract) — mirrored early, the canvas fetches it before the checkpoint
			# commit lands and caches a Missing placeholder.
			self.emit_to_page("tool_batch", operations=applied, after_commit=True)
		return results, applied

	def skill_missing(self, tool) -> str | None:
		"""A skill-bound tool called before its skill reached the model (it named one
		it was never offered)."""
		return self.require_skill(tool.skill) if tool and tool.skill else None

	def run_handler(self, tool, op: dict) -> str:
		"""Run a server tool's handler, turning a crash into a tool result.

		An unguarded handler takes the whole turn down: the exception unwinds to
		run_turn, which can only apologise and abandon everything else the turn was
		going to do. Seen live from a duplicate token id and from an image URL the
		provider could not fetch. Reported as FAILED instead, which the tools already
		use for expected failures, so the model can adjust and carry on. The savepoint
		keeps a half-applied write from riding along."""
		if missing := self.skill_missing(tool):
			return missing
		savepoint = f"tool_{self.server_mutations}"
		frappe.db.savepoint(savepoint)
		try:
			return tool.handler(self, op["args"])
		except CancelledError:
			raise
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			logger.warning(f"tool {op['tool_name']} raised: {e}", exc_info=True)
			return f"FAILED: {op['tool_name']} errored ({type(e).__name__}: {e}). Adjust and try again."

	def run_op(self, op: dict, client_results: dict[int, str]) -> str | None:
		"""Produce one tool call's result string. Client ops were already applied by
		apply_client_ops; server ops run their handler here. Returns None when a
		terminal tool ended the turn (its handler emitted the card and persisted it)."""
		kind = self.op_kind(op)
		if kind == "client":
			return client_results[id(op)]
		if kind == "withheld":
			return f"FAILED: {op['tool_name']} is not available on this site. Use the tools you were given."
		if kind == "unavailable":
			return (
				f"FAILED: {op['tool_name']} isn't available to this user on this site. Use the other tools."
			)
		if kind == "unknown":
			return f"FAILED: there is no tool named {op['tool_name']}. Use only the tools you were given."
		if kind == "other_page":
			return self.edit_other_page(op)
		tool = self.registry.get(op["tool_name"])
		if kind == "terminal":
			# A terminal handler may DECLINE by returning a string (e.g. "that DocType
			# already exists") — the reason goes back as a tool result and the loop
			# continues. None = the card was emitted and the turn is over.
			return self.handle_terminal(op)
		if kind == "artifact":
			# Generation is a STEP of the turn: the generator streams the page live (the
			# canvas preview), persists the page, and the loop continues — so the model
			# can add scripts, verify, and refine in the same turn.
			content, ops = self.run_generation_step(tool, op)
			self.unreviewed_build = self.unreviewed_build or bool(ops)
			self.applied_operations.extend(ops)
			if ops:
				# The authoritative op replaces the throwaway streamed preview with
				# the server's block tree (shared ids), once the page it carries is committed.
				self.emit_to_page("tool_batch", operations=ops, after_commit=True)
			return content
		entry = self.begin_activity(op["tool_name"], op["args"])
		if op["tool_name"] in SNAPSHOT_TOOLS:
			self.ensure_revert_snapshot()
		content = self.run_handler(tool, op)
		if op["tool_name"] == "preview_page" and not str(content).startswith("FAILED"):
			self.unreviewed_build = False
		self.end_activity(entry)
		self.drain_queued_ops()
		if op["tool_name"] not in READ_ONLY_SERVER_TOOLS and not str(content).startswith("FAILED"):
			self.server_mutations += 1
			if op["tool_name"] in SCRIPT_TWIN_TOOLS:
				# Mirror the server-applied script op so the open editor updates its
				# script list / undo tracking — flagged so the canvas does NO DB work.
				op["args"]["server_applied"] = True
				self.applied_operations.append(op)
				self.emit_to_page("tool_batch", operations=[op], after_commit=True)
		return content

	def commit_round_text(self, text: str, applied: list[dict]) -> None:
		"""Close off a tool-calling round's narration. The words were already streamed
		as they were written; this fixes them in the timeline so the next round starts
		with a clean slate, and stands in with a description of the ops when the model
		called tools without saying anything."""
		note = next_steps.split(text or "")[0].strip()
		if not note and applied:
			note = self.describe_operations(applied)
		self.live_text = self.live_shown = ""
		self.add_step("text", status="done", text=note)

	def stream_visible(self) -> None:
		"""Stream what the model wrote since the last chunk, short of any next-step
		tags: those become buttons under the reply, never text."""
		shown = next_steps.visible(self.live_text)
		if len(shown) > len(self.live_shown):
			self.emit("stream", chunk=shown[len(self.live_shown) :])
			self.live_shown = shown

	def flush_pending_images(self, messages: list[dict]) -> None:
		"""Images a tool captured this round (preview_page screenshots) ride a
		follow-up user message — appended only after every role:"tool" result,
		as the OpenAI message shape requires."""
		for img in self.pending_images:
			messages.append(
				{
					"role": "user",
					"content": [
						{"type": "text", "text": img["caption"]},
						{"type": "image_url", "image_url": {"url": img["data_url"]}},
					],
				}
			)
		self.pending_images.clear()

	def read_notes(self, messages: list[dict]) -> None:
		"""Messages the user sent while this turn ran, read in between rounds. Each is
		saved as a user message of its own so later turns see it too."""
		for note in AISession.pop_notes(self.session_id):
			AISession.try_append_message(
				self.session_id,
				"user",
				note,
				message_type="chat",
				task_type="agent",
				metadata={"canvasTheme": self.canvas_theme, "effort": self.effort.level},
			)
			messages.append({"role": "user", "content": f"(Sent while you were working.)\n{note}"})
			self.emit("note", text=note)

	# --- orchestration ----------------------------------------------------

	def emit_cancelled(self) -> None:
		msg = "Stopped. Kept what was built so far." if self.applied_operations else "Cancelled."
		msg += self.page_changes.dropped_note()
		AISession.try_append_message(
			self.session_id,
			"assistant",
			msg,
			message_type="status",
			metadata={"status": "cancelled", **self.page_marks()},
		)
		self.emit("complete", message=msg, after_commit=True)

	def fail_turn(self, message: str) -> None:
		"""End the turn with a persisted error message + error event."""
		message += self.page_changes.dropped_note()
		AISession.try_append_message(
			self.session_id,
			"assistant",
			message,
			message_type="status",
			metadata={"status": "error", **self.page_marks()},
		)
		self.emit("error", message=message, after_commit=True)

	@staticmethod
	def log_failure(title: str, message: str) -> bool:
		"""The turn's failure in the Error Log. False when the row could not be written, as
		in a transaction an error aborted (frappe's log_error raises, or on newer versions
		logs and returns nothing)."""
		try:
			return bool(frappe.log_error(title, message))
		except Exception:
			return False

	def fail_unexpectedly(self) -> None:
		"""The last resort when a turn, or the commit that ends it, raises. What the
		transaction held is gone with its rollback, the end event queued for after
		the commit included, so the error is sent at once. Never raises."""
		error = sys.exc_info()[1]
		message = llm.GENERIC_FAILURE
		# a turn that failed hands nothing on, as its card would not have
		self.hands_on = False
		try:
			logger.error(f"Agent turn failed: {redacted_traceback()}")
			message = llm.user_facing_error(error) + self.page_changes.dropped_note()
			frappe.db.rollback()
			self.log_failure("AgentRunner.run", redacted_traceback())
			AISession.try_append_message(
				self.session_id,
				"assistant",
				message,
				message_type="status",
				metadata={"status": "error", **self.page_marks()},
			)
			# before the event, so the chat's reload on it finds the row
			self.checkpoint()
		except Exception:
			logger.error(f"Agent turn could not save its error: {redacted_traceback()}")
			try:
				frappe.db.rollback()
			except Exception:
				pass
		if self.turn_record:
			TurnState.ending(self.session_id, self.turn_record, self.effort.lock_ttl)
		try:
			self.emit("error", message=message)
		except Exception:
			logger.error(f"Agent turn could not send its error: {redacted_traceback()}")

	def run(self):
		if self.stopped_while_queued():
			return
		# Clear any stale cancel flag or notes from a previous turn before starting.
		self.clear_cancel_flag()
		AISession.clear_notes(self.session_id)
		started = time.monotonic()
		logger.info(
			f"AgentRunner.run: page_id={self.page_id}, model={self.model}, "
			f"session_id={self.session_id}, user={self.user}"
		)

		# One turn per session at a time — an atomic Redis lock with a TTL, so a
		# crashed worker can never brick the session (the old is_running DB flag did).
		if self.session_id:
			self.run_token = AISession.start_run(self.session_id, self.effort.lock_ttl)
			if self.run_token is None:
				logger.warning(f"AgentRunner.run: session {self.session_id} already running, rejecting")
				# a queued record may be this job's, which will never run now
				TurnState.drop_queued(self.session_id, self.turn_ticket)
				self.emit(
					"error", message="Another AI request is still processing. Please wait for it to finish."
				)
				return
			self.turn_record = TurnState.running(
				self.session_id, self.run_token, self.effort.lock_ttl, self.turn_ticket
			)
		stopped = bool(self.turn_record) and self.turn_record["state"] == "cancelled"
		if stopped:
			self.turn_record = None
		heartbeat = Heartbeat.start(self.session_id) if self.session_id and not stopped else None

		try:
			if stopped:
				# Stop came while the turn waited for a worker: end it before any model call.
				self.emit_cancelled()
			else:
				self.run_turn(started)
			if not self.ended:
				logger.error(
					f"AgentRunner.run: turn on session {self.session_id} ended without telling the chat"
				)
				self.fail_turn(llm.GENERIC_FAILURE)
			# The chat reloads the session on the end event, before the lock below is let go.
			if self.turn_record:
				TurnState.ending(self.session_id, self.turn_record, self.effort.lock_ttl)
			# Sends the end event queued for after the commit. Here rather than in the job
			# wrapper: a failing commit lands below, and the lock goes once the chat has heard.
			self.checkpoint()
		except Exception:
			# Nothing may leave a turn without an end the chat can see, and a raise
			# would make execute_job re-run the whole turn on a deadlock (and bill it again).
			self.fail_unexpectedly()
		finally:
			if heartbeat:
				heartbeat.stop()
			self.clear_cancel_flag()
			# Unread ones go back to the chat, which sends them as the next turn.
			AISession.clear_notes(self.session_id)
			for key, token in self.held_locks:
				locks.release(key, token)
			self.held_locks = []
			if self.session_id:
				TurnState.end(self.session_id, self.run_token)
				AISession.end_run(self.session_id, self.run_token)
			self.queue_next_build()

	def stopped_while_queued(self) -> bool:
		"""Stop came while this turn waited for a worker: it ends here, before it touches the
		session, where the user may have started another turn since. Only while none has does
		the chat hear: the end would close that turn's bubble."""
		stop = TurnState.stopped(self.session_id, self.turn_ticket) if self.session_id else None
		if stop == "superseded":
			logger.info(f"AgentRunner.run: turn stopped while queued on session {self.session_id}")
		elif stop:
			try:
				self.emit_cancelled()
				self.checkpoint()
			except Exception:
				self.fail_unexpectedly()
		return bool(stop)

	def run_turn(self, started: float):
		# Load the page into the authoritative working tree, under the page lock.
		if self.page_id and self.tree is None:
			if self.load_page(self.page_id).startswith("FAILED"):
				# Shown verbatim in the chat — human words, no internal page id.
				self.fail_turn("Another AI request is still working on this page. Try again in a moment.")
				return
			self.inherit_card_revert()
		if self.tree is None:
			self.tree = WorkingTree(None)

		# Every turn runs on the model the user picked: edit taste matters as much as
		# generation taste, and silently swapping a deliberately-picked model is the
		# surest way to degrade output.
		self.loop_model = self.model
		self.unavailable_tools = self.registry.unavailable(self)
		label = ModelRegistry.get_label(self.loop_model)
		self.emit("progress", message=f"Thinking with {label}" if label else "Thinking…")

		messages = self.build_messages()
		summary_text = ""

		try:
			for round_index in range(MAX_ROUNDS):
				# A cancel that landed mid-round (e.g. during a generation stream that
				# kept its partial page) ends the turn HERE, before another paid call.
				if round_index and self.is_cancelled():
					raise CancelledError
				self.refresh_cache_markers(messages)
				try:
					tool_operations, summary_text, raw_tool_calls = self.call_tool_llm(messages)
				except NotesSentNow:
					self.read_notes(messages)
					continue
				self.record_round(round_index, tool_operations, summary_text)
				if self.finish_reasons[-1:] == [llm.REFUSED]:
					# a refusal can cut a reply off mid-call, so nothing of this round is applied
					raise llm.Refused

				if not tool_operations:
					if self.ran_out_of_room(summary_text):
						messages.append({"role": "user", "content": OUT_OF_ROOM_NUDGE})
						continue
					self.stop_reason = "model_finished"
					break

				# Apply block/script ops FIRST — the canvas updates live, and a terminal
				# tool in the same round can no longer silently discard them.
				client_ops = [op for op in tool_operations if self.op_kind(op) == "client"]
				client_results, applied = self.apply_client_ops(client_ops)

				# Committed for a terminal round too: the sentence the model writes
				# before a card ("I'll settle the direction first…") is part of the
				# conversation, and present_ui persists the timeline with the card.
				self.commit_round_text(summary_text, applied)

				messages.append(
					{"role": "assistant", "content": summary_text or None, "tool_calls": raw_tool_calls}
				)
				turn_over = False
				self.round_calls = [
					{"op": op, "kind": self.op_kind(op), "result": client_results.get(id(op))}
					for op in tool_operations
				]
				for tc, op, call in zip(raw_tool_calls, tool_operations, self.round_calls, strict=True):
					content = self.run_op(op, client_results)
					if content is None:
						turn_over = True  # terminal card emitted + persisted
						break
					call["result"] = content
					messages.append({"role": "tool", "tool_call_id": tc["id"], "content": content})
				if turn_over:
					return
				results = [m["content"] for m in messages[-len(raw_tool_calls) :]]
				if reply := self.turn_reply(tool_operations, results):
					summary_text = reply
					self.stop_reason = "model_finished"
					self.checkpoint()
					break
				self.flush_pending_images(messages)
				self.read_notes(messages)
				self.checkpoint()
			else:
				# Loop ran the full MAX_ROUNDS without the model finishing — a very large
				# bulk edit or a stuck loop. The work done so far still applies.
				self.stop_reason = "max_rounds"

		except CancelledError:
			self.emit_cancelled()
			return
		except llm.Refused:
			# the model's safety checks declined to go on: what earlier rounds did stays, and the reply
			# says why, as a reply rather than as an error
			logger.info(f"Agent turn stopped by a refusal from {self.loop_model}")
			self.stop_reason = "refused"
			summary_text = llm.REFUSAL_NOTE
		except llm.UsageLimitError as e:
			# the site's allowance is spent: nothing failed, and the message says when it renews
			logger.info(f"Agent turn stopped by the site key allowance: {e}")
			self.fail_turn(llm.user_facing_error(e))
			return
		except Exception as e:
			logger.error(f"Agent LLM call failed: {redacted_traceback()}")
			if not self.log_failure(f"Agent LLM call failed: {e}", "AgentRunner.run"):
				# A Postgres error aborted the transaction: no write lands until a rollback,
				# the chat's error row included. This round's unsaved work goes with it;
				# earlier rounds are committed (checkpoint).
				frappe.db.rollback()
				self.log_failure(f"Agent LLM call failed: {e}", "AgentRunner.run")
			# Never the raw provider/exception string: it can leak internals (keys, model
			# ids, stack detail). Full error is logged above.
			self.fail_turn(llm.user_facing_error(e))
			return

		self.finish_turn(summary_text, started)

	def ran_out_of_room(self, text: str) -> bool:
		"""The step hit max_tokens before saying or calling anything."""
		if text or self.finish_reasons[-1:] != ["length"] or self.out_of_room_nudges >= OUT_OF_ROOM_NUDGES:
			return False
		self.out_of_room_nudges += 1
		return True

	def turn_reply(self, ops: list[dict], results: list[str]) -> str:
		"""The reply that ends the turn now, if any: never while a page generated this
		turn is still unreviewed."""
		return "" if self.unreviewed_build else self.closing_reply(ops, results)

	@staticmethod
	def closing_reply(ops: list[dict], results: list[str]) -> str:
		"""An edit_page `reply` ends the turn without another round when nothing in the
		round still needs a look: every call landed, and none was a read (a preview, a
		page) whose result the model has yet to see."""
		replies = [
			reply
			for op in ops
			if op["tool_name"] == "edit_page" and (reply := str(op["args"].get("reply") or "").strip())
		]
		if not replies or any(op["tool_name"] in READ_ONLY_SERVER_TOOLS for op in ops):
			return ""
		return "" if any("FAILED" in str(result) for result in results) else replies[-1]

	def checkpoint(self) -> None:
		"""Make this round's work durable. A turn runs as a background job, and a job
		that raises rolls the WHOLE transaction back (background_jobs.execute_job) —
		without this, a provider timeout in round 7 would discard the pages, scripts
		and messages written in rounds 1-6. It is also what lets the editor and the
		chat, both separate requests, see a long turn progress instead of nothing
		until it ends. One commit per round: individual tools never commit."""
		frappe.db.commit()  # nosemgrep

	def finish_turn(self, summary_text: str, started: float):
		"""Wrap up a completed loop: pick/emit the final summary and persist the turn."""
		summary_text, suggestions = next_steps.split(summary_text)
		if self.page_changes and not summary_text:
			summary_text = self.page_changes.reply()
		if not self.applied_operations and not summary_text:
			# A soft miss, not a failure: the model may have done real tool work (reads)
			# and just failed to write its reply. Warn — and persist, so the turn doesn't
			# vanish on reload.
			logger.warning("Agent returned empty response (no text; tools=%d)", len(self.tool_steps()))
			if self.server_mutations:
				note = "Done. The steps above were applied (I skipped the write-up)."
			elif self.tool_steps():
				note = (
					"I gathered that information but didn't write up a reply. Ask me again and I'll answer."
				)
			else:
				note = "I came back empty on that one. Try rephrasing your request."
			metadata = {"status": "warning"}
			if timeline := self.timeline():
				metadata["steps"] = timeline
			AISession.try_append_message(
				self.session_id, "assistant", note, message_type="status", metadata=metadata
			)
			self.emit("error", message=note, warning=True, after_commit=True)
			return

		# Block/script edits and generation ops were already emitted incrementally inside
		# the loop (live canvas progress); nothing more to emit here.
		generated = any(op["tool_name"] == "generate_page" for op in self.applied_operations)
		if not summary_text:
			if generated:
				# Skip a summary call after generation (the page arg would bloat its
				# context); send a fixed nudge instead.
				summary_text = "Created the page. Ask me to refine it — adjust styles, add sections, or change the layout."
			else:
				# Block/script edits with no model text: synthesise the summary from
				# the ops rather than making a second LLM call. The canvas already
				# updated from the tool_batch above; this just ends the turn sooner.
				summary_text = self.describe_operations(self.applied_operations)
		# The final round's words already reached the chat as they were written. Only
		# say it again when it is NOT what the user is looking at — a synthesised
		# summary, or one of the guards above having replaced what the model wrote.
		if summary_text != next_steps.split(self.live_text)[0]:
			self.emit("stream", chunk=summary_text, replace=True)

		# Hit the per-turn round cap → the work is INCOMPLETE. Say so, so a big edit
		# doesn't look finished; the user can reply "continue" to resume from here.
		if self.stop_reason == "max_rounds":
			hint = '\n\n⚠️ I hit my edit-step limit for one turn before finishing — reply "continue" and I\'ll pick up where I left off.'
			summary_text += hint
			self.emit("stream", chunk=hint)

		elapsed_ms = round((time.monotonic() - started) * 1000)
		logger.info(
			"AI turn done | page=%s rounds=%d llm_calls=%d prompt_tokens=%d "
			"cached_tokens=%d completion_tokens=%d total_tokens=%d tool_failures=%d "
			"stream_retries=%d elapsed_ms=%d stop=%s",
			self.page_id,
			len(self.trace),
			self.usage["calls"],
			self.usage["prompt_tokens"],
			self.usage["cached_tokens"],
			self.usage["completion_tokens"],
			self.usage["total_tokens"],
			len(self.tool_failures),
			self.stream_retries,
			elapsed_ms,
			self.stop_reason or "model_finished",
		)
		final_metadata = {
			"status": "complete",
			"model": self.model,
			**self.page_marks(),
			"operations": len(self.applied_operations),
			# Trace for the agent debugger: why the turn ended + what the model did each
			# round. Explains cases like "only 2 blocks updated" at a glance.
			"debug": {
				"stopReason": self.stop_reason or "model_finished",
				"loopModel": self.loop_model,
				"effort": self.effort.level,
				"rounds": len(self.trace),
				"argsRepaired": self.args_repaired,
				"finishReasons": self.finish_reasons,
				"toolFailures": self.tool_failures,
				"streamRetries": self.stream_retries,
				"tokens": self.usage,
				# How much room the conversation has: the loop model's window; the
				# latest call's prompt_tokens (per_call) is the current context size.
				"contextWindow": ModelRegistry.context_window(self.loop_model),
				"elapsedMs": elapsed_ms,
				"trace": self.trace,
			},
		}
		if self.build_page:
			# Revert restores onto the open canvas, and this turn's page isn't on it.
			final_metadata["buildPage"] = {**self.build_page, "built": self.page_built()}
		elif self.revert_snapshot:
			final_metadata["revertSnapshot"] = self.revert_snapshot
			# a chat goes on across pages, and a snapshot only restores onto its own
			final_metadata["pageId"] = self.page_id
		if self.plugins_written:
			final_metadata["plugins"] = self.plugins_written
		if self.web_sources:
			final_metadata["sources"] = self.web_sources
		if suggestions:
			final_metadata["suggestions"] = suggestions
		if timeline := self.timeline():
			# The turn's timeline — rendered live from step events, rehydrated from
			# here on a session reload.
			final_metadata["steps"] = timeline
		AISession.try_append_message(
			self.session_id,
			"assistant",
			summary_text or f"Applying {len(self.applied_operations)} change(s).",
			message_type="chat",
			task_type="agent",
			metadata=final_metadata,
		)
		self.propose_page_changes()
		self.maybe_name_session()
		self.build_next_page()
		self.emit("complete", message=summary_text or "Done", after_commit=True)

	def page_built(self) -> bool:
		"""Whether the page this build turn works on holds a page now. A page is approved empty, and
		the turn after an Apply on a card its build raised may only wrap up what that build made."""
		return bool(self.applied_operations or (self.page_root() or {}).get("children"))

	def propose_page_changes(self) -> None:
		"""The confirm card for the turn's other-page edits and new pages, after the
		reply so it is the chat's last message (only that one takes a click). The
		complete event's session reload brings it in. Approved pages still to build
		wait for its answer: a build turn starting now would put the card out of reach."""
		if not self.page_changes:
			return
		AISession.try_append_message(
			self.session_id,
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

	def build_next_page(self) -> None:
		"""Approved new pages are built one turn each; this turn hands on the rest,
		or its card does once the user answers it."""
		self.hands_on = bool(self.next_builds and not self.page_changes)

	def queue_next_build(self) -> None:
		"""Queue the build this turn hands on, now that it has let the session go: queued
		while the turn still held it, a worker quick to start it would find the session
		busy, and the chain would stop there."""
		if not self.hands_on:
			return
		from builder.ai.api import queue_page_build

		try:
			# the next build takes over this turn's slot, so a busy site can't break the chain
			if queue_page_build(self.session_id, self.next_builds, self.user, self.turn_ticket):
				self.turn_ticket = None
			self.checkpoint()
		except Exception:
			logger.error(f"AgentRunner: could not queue the next page build: {redacted_traceback()}")
			try:
				frappe.db.rollback()
			except Exception:
				pass

	def maybe_name_session(self) -> None:
		"""The first completed turn names the chat: a short generated title reads
		better in the session switcher than the raw first prompt ("Collection page
		for The Pieces" vs "Create a collection page and link it here")."""
		if not self.session_id or frappe.db.get_value(AISession.DOCTYPE, self.session_id, "title"):
			return
		first = frappe.db.get_value(
			AISession.MESSAGE_DOCTYPE,
			{"session": self.session_id, "role": "user"},
			"content",
			order_by="creation asc",
		)
		if not first:
			return
		try:
			title = llm.complete(
				self.model,
				[
					{
						"role": "user",
						"content": (
							"Name this website-builder chat in 2-5 words — what it's about, not what was "
							"asked. Title case, no quotes, no trailing punctuation. Reply with the title "
							f"only.\nFirst message: {first[:400]}"
						),
					}
				],
				{"max_tokens": 24, "temperature": 0.3},
				stream=False,
				api_key=self.api_key,
			)
			title = (title or "").strip().strip("\"'.").strip()
			if 0 < len(title) <= 60 and "\n" not in title:
				frappe.db.set_value(AISession.DOCTYPE, self.session_id, "title", title, update_modified=False)
		except Exception as e:
			logger.warning("session title generation skipped: %s", e)

	def handle_terminal(self, op: dict) -> str | None:
		"""Run a terminal tool's handler (which emits the appropriate event and
		persists the message). Returns the handler's return value: None = the turn
		is over (question/plan/confirm card emitted); a string = the handler DECLINED
		(invalid proposal) and the loop should continue with that as the tool result."""
		tool = self.registry.get(op["tool_name"])
		if missing := self.skill_missing(tool):
			return missing
		if self.page_changes:
			return (
				"FAILED: this turn prepared changes to other pages, and the card asking the user to "
				"confirm them only appears when the turn ends normally. Finish with your reply now; "
				"ask anything else on your next turn."
			)
		if not (tool and tool.handler):
			return None
		if tool.needs_approval:
			asked = tool.needs_approval(self, op["args"])
			if isinstance(asked, PendingAction):
				# the handler waits for the user, and runs only on Apply
				request_confirmation(self, tool.name, asked.summary, asked.args)
				return None
			if asked is not None:
				return asked
		return tool.handler(self, op["args"])

	def run_generation_step(self, tool, op: dict) -> tuple[str, list[dict]]:
		"""Run generate_page as one STEP of the turn. The generator persists the page
		server-side; point the working tree at the result so the model can read back —
		and build on — what it just made (scripts, surgical fixes, one verify pass)."""
		if not self.page_id:
			return ("FAILED: no page is open.", [])
		if missing := self.require_skill("new-page"):
			return missing, []
		entry = self.build_step = self.begin_activity(op["tool_name"], op["args"])
		self.ensure_revert_snapshot()  # generation replaces the block tree
		try:
			ops = tool.generator(self, op["args"])
		finally:
			# a generation the model refused ends the turn, and must not leave its step spinning
			self.build_step = None
			self.end_activity(entry)
		cut_short = AISession.notes_wanted_now(self.session_id)
		if not ops:
			if cut_short:
				return (
					"The user sent a note before the page built. Read it (next message) and act on it.",
					[],
				)
			return ("FAILED: generation produced nothing. Retry generate_page with a fuller brief.", [])
		root = ops[0]["args"]["blocks"][0]
		self.tree = WorkingTree(root)
		lead = (
			"The build stopped early for the user's note (next message), so the page holds only the "
			"sections written so far. Act on the note first, rebuilding if it changes the page; else "
			if cut_short
			else "Page generated and saved. Now "
		)
		return (
			f"{lead}finish the build: add the page scripts the brief "
			"calls for (set_page_script), preview_page it and fix what's broken with edit_page, "
			"preview again only to confirm a layout fix, then finish with a short summary."
			f"{self.script_hook_gap_note(root)}{composition_notes(root)}{self.dropped_lines_note()}\n"
			f"{render_page_context(root, sets=self.style_sets)}",
			ops,
		)

	def show_build_progress(self, blocks: list) -> None:
		"""Off-screen there is no canvas to watch the page grow on, so the build step
		names the section being written."""
		if not (self.off_screen and self.build_step and blocks):
			return
		sections = [s for s in blocks[0].get("children") or [] if isinstance(s, dict)]
		if not sections:
			return
		self.build_step["summary"] = f"Section {len(sections)}: {block_label(sections[-1])}"
		self.emit("step", **self.build_step)

	def dropped_lines_note(self) -> str:
		if not (errors := self.generation_errors):
			return ""
		listed = "; ".join(errors[:6])
		return (
			f"\nDROPPED LINES: {len(errors)} line(s) of the generated page did not parse ({listed}). "
			"Whatever they held is missing: put it back with edit_page."
		)

	def script_hook_gap_note(self, root: dict) -> str:
		"""The class-contract check: scripts written in parallel with generation
		target class hooks the generated blocks must carry — a missing hook silently
		kills the behaviour (seen live: scripts selecting .suraj-project-card on a
		page whose blocks only carried .suraj-reveal). Compare the attached scripts'
		querySelector targets and CSS class selectors against the blocks' classes
		and tell the model NOW, while it can still patch with edit_page."""
		if not self.page_id:
			return ""
		names = frappe.db.get_all(
			"Builder Page Client Script",
			filters={"parent": self.page_id, "parenttype": "Builder Page"},
			pluck="builder_script",
		)
		if not names:
			return ""
		scripts = frappe.get_all(
			"Builder Client Script", filters={"name": ["in", names]}, fields=["script_type", "script"]
		)
		selected, runtime_added, css_used = set(), set(), set()
		for s in scripts:
			text = s.script or ""
			if s.script_type == "CSS":
				css_used.update(re.findall(r"\.([a-zA-Z][\w-]{2,})", text))
			else:
				selected.update(re.findall(r"""querySelector(?:All)?\(\s*['"]\.([\w-]+)""", text))
				# Classes the JS creates/toggles at runtime are not expected on blocks.
				runtime_added.update(
					re.findall(r"""classList\.(?:add|remove|toggle)\(\s*['"]([\w-]+)""", text)
				)
				runtime_added.update(re.findall(r"""\.className\s*=\s*['"]([\w\s-]+)['"]""", text))
		blob = json.dumps(root)
		present = set(re.findall(r'"([^"]+)"', " ".join(re.findall(r'"classes":\s*\[([^\]]*)\]', blob))))
		missing_js = sorted(selected - present - runtime_added)
		missing_css = sorted(css_used - present - runtime_added - selected)[:8]
		if not missing_js and not missing_css:
			return ""
		parts = ["\nCLASS CONTRACT CHECK:"]
		if missing_js:
			parts.append(
				f"your JS selects {', '.join('.' + c for c in missing_js)} but NO block carries "
				"those classes, so that behaviour will never fire. Add each class to the intended "
				"blocks (edit_page) or rewrite the script."
			)
		if missing_css:
			parts.append(
				f"CSS rules target unused classes: {', '.join('.' + c for c in missing_css)} — "
				"apply them to the intended blocks or they are dead styling."
			)
		return " ".join(parts)


def run_agent_job(prompt: str, model: str, turn_ticket: str | None = None, **kwargs):
	# Resolved here so the key never sits in Redis; jobs queued by older code still pass one.
	kwargs.pop("api_key", None)
	# ...and jobs queued before a turn could carry several images pass one, by its old names.
	if image := kwargs.pop("image_url", None):
		kwargs["images"] = [{"data": image, "url": kwargs.get("image_file_url") or ""}]
	kwargs.pop("image_file_url", None)
	runner = None
	try:
		runner = AgentRunner(prompt, model, llm.resolve_api_key(model), turn_ticket=turn_ticket, **kwargs)
		runner.run()
	finally:
		if runner is None and kwargs.get("session_id"):
			# the turn never started, so the chat must not go on waiting for it
			TurnState.drop_queued(kwargs["session_id"], turn_ticket)
		TurnQueue.release(runner.turn_ticket if runner else turn_ticket)
