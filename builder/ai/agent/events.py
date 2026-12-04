"""What the chat sees of a turn: its realtime events, the timeline of steps saved
with the reply, and the answer text streamed so far.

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
                           verbatim so both sides share block ids)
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

import time

import frappe

from builder.ai.agent import next_steps
from builder.ai.agent.page_changes import page_row

EVENT_PREFIX = "ai_chat"

# Tools that already surface as their own card in the chat (clarify question, plan,
# task group) — no activity line for them. An edit to another page writes its own step,
# with what it changes.
ACTIVITY_SILENT = frozenset({"present_ui", "edit_other_page"})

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


class TurnEvents:
	def __init__(self, user: str, session_id: str | None, page_id: str | None, open_page_id: str | None):
		self.user = user
		self.session_id = session_id
		# The page this turn works on, and the one open in the user's editor, where the
		# chat lives. They differ only while Bob builds a page the user approved.
		self.page_id = page_id
		self.open_page_id = open_page_id or page_id
		# The realtime channel: the page the chat is attached to.
		self.channel = self.open_page_id or session_id
		# The page an off-screen turn builds: every event names it, so the chat can
		# show the whole turn as one line about that page.
		self.build_page = page_row(page_id) if self.off_screen else None
		# The turn's timeline, streamed to the chat as ai_chat_step events and persisted
		# on the final message: what the model thought about, the tools it ran, and the
		# narration it wrote between rounds — in the order they happened.
		self.steps: list[dict] = []
		# step id -> monotonic start, so a step can be timed without the clock riding
		# along into the emitted event and the persisted metadata.
		self.step_starts: dict[int, float] = {}
		# step id -> the past-tense label finish_step swaps in (see begin_activity).
		self.step_done_summaries: dict[int, str] = {}
		# The generate_page step while it runs, for off-screen progress (show_build_progress).
		self.build_step: dict | None = None
		# What the chat is currently showing as the live answer: the text streamed
		# since the last round was committed. finish_turn compares against it so a
		# summary already on screen isn't said twice.
		self.live_text = ""
		# The part of live_text streamed so far: it stops short of next-step tags.
		self.live_shown = ""

	@property
	def off_screen(self) -> bool:
		return bool(self.page_id and self.page_id != self.open_page_id)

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

	# --- answer text --------------------------------------------------------

	def stream_text(self, text: str) -> None:
		"""Stream the model's words as it writes them, short of any next-step tags:
		those become buttons under the reply, never text."""
		self.live_text += text
		shown = next_steps.visible(self.live_text)
		if len(shown) > len(self.live_shown):
			self.emit("stream", chunk=shown[len(self.live_shown) :])
			self.live_shown = shown

	def clear_text(self) -> None:
		"""Take the streamed text off the screen, before a retry sends it again."""
		if self.live_text:
			self.live_text = self.live_shown = ""
			self.emit("stream", chunk="", replace=True)

	def add_narration(self, note: str) -> None:
		"""Fix a round's narration in the timeline, so the next round streams afresh."""
		self.live_text = self.live_shown = ""
		self.add_step("text", status="done", text=note)

	# --- timeline -----------------------------------------------------------

	def add_step(self, kind: str, **fields) -> dict:
		"""Append one timeline entry and stream it. Steps are upserted client-side by
		id, so a running step is finished by re-emitting the same entry."""
		step = {"id": len(self.steps), "kind": kind, **fields}
		self.steps.append(step)
		self.emit("step", **step)
		return step

	def finish_step(self, step: dict | None, started: float | None = None, **fields) -> None:
		if step is None:
			return
		step["status"] = "done"
		if started is not None:
			step["ms"] = round((time.monotonic() - started) * 1000)
		step.update(fields)
		self.emit("step", **step)

	@property
	def tool_steps(self) -> list[dict]:
		return [s for s in self.steps if s.get("kind") == "tool"]

	@property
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

	def begin_activity(
		self, tool_name: str, args: dict, label: tuple[str, str] | None = None, tree=None
	) -> dict | None:
		"""A running tool step. `tree` names the blocks the call refers to."""
		if tool_name in ACTIVITY_SILENT:
			return None
		entry = self.add_step(
			"tool",
			tool=tool_name,
			summary=activity_summary(tool_name, args, tree, done=False, label=label),
			status="running",
		)
		self.step_starts[entry["id"]] = time.monotonic()
		# Resolved now, while args/tree still describe the call; finish_step swaps it in.
		self.step_done_summaries[entry["id"]] = activity_summary(tool_name, args, tree, label=label)
		return entry

	def end_activity(self, entry: dict | None) -> None:
		if entry is None:
			return
		self.finish_step(
			entry,
			started=self.step_starts.pop(entry["id"], None),
			summary=self.step_done_summaries.pop(entry["id"], entry.get("summary")),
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
