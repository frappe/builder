"""What the chat sees of a turn: its realtime events, the timeline of steps saved
with the reply, and the answer text streamed so far.

Realtime event contract (consumed by the frontend). Every event name is
suffixed with the CHANNEL, the chat's home (Workspace.channel), such as
`page:<page id>`, `dashboard` or a plugin's home, e.g. `ai_chat_stream_<channel>`:

    ai_chat_progress       {message}
    ai_chat_stream         {chunk, kind?, replace?}  kind="page_blocks" {blocks} → live
                                            canvas preview frame of a page still being
                                            generated; kind="reasoning" → append to the
                                            open thinking step; absent → append to the
                                            live answer text. replace=True means this
                                            chunk REPLACES the live answer (a guard
                                            rewrote it, a retry is re-sending, or it
                                            is the whole text so far, sent with each
                                            save for a chat that reloaded).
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
    ai_chat_agent          {seconds}   an agent working through the MCP connector wrote the
                                       page: the editor stays read-only for `seconds`, and
                                       0 ends that (builder/mcp/tools/pages.py)

All events also carry {session_id} and the workspace's tags (Workspace.event_tags),
such as {page_id} for a page chat. Clarify messages are persisted+committed
before the event fires, so a session reload on receipt is race-free.
"""

import time

import frappe

from builder.ai.agent import next_steps
from builder.ai.session import AISession

EVENT_PREFIX = "ai_chat"
# A chat that reloads mid-turn reads the turn so far from Redis. Each save writes the
# whole text, so streamed text and reasoning save at most this often.
LIVE_SAVE_SECONDS = 0.5


class TurnEvents:
	def __init__(self, user: str, session_id: str | None, channel: str | None, tags: dict | None = None):
		self.user = user
		self.session_id = session_id
		# From the workspace (Workspace.channel), else the session's.
		self.channel = channel or session_id
		# Fields every event carries, from the workspace (Workspace.event_tags).
		self.tags = tags or {}
		# The turn's timeline, streamed to the chat as ai_chat_step events and persisted
		# on the final message: what the model thought about, the tools it ran, and the
		# narration it wrote between rounds — in the order they happened.
		self.steps: list[dict] = []
		# step id -> monotonic start, so a step can be timed without the clock riding
		# along into the emitted event and the persisted metadata.
		self.step_starts: dict[int, float] = {}
		# step id -> the past-tense label finish_step swaps in (see begin_activity).
		self.step_done_summaries: dict[int, str] = {}
		# The tool step running now, whose handler may report what the call did.
		self.activity: dict | None = None
		# What the model wrote this round, next-step tags included. The turn's end
		# compares its summary with this, so a reply already on screen isn't sent twice.
		self.raw_text = ""
		# next_steps.visible(raw_text): the part the chat has been sent.
		self.visible_text = ""
		# When the turn so far was last saved for a chat that reloads (save_live_turn).
		self.saved_at = 0.0

	def emit(self, suffix: str, *, after_commit: bool = False, channel: str | None = None, **kwargs):
		# `channel` sends one event elsewhere, such as a canvas event to the page it
		# changes (PageWorkspace.emit_to_canvas). kwargs override the tags.
		#
		# after_commit=True for any event whose handler READS what this turn just wrote
		# (a reload, a refetch, the final transcript): frappe holds the emit until the
		# transaction lands and drops it on rollback, so the client can never fetch
		# state that doesn't exist yet. Live narration (stream/progress) emits at once.
		event = f"{EVENT_PREFIX}_{suffix}"
		if channel := channel or self.channel:
			event = f"{event}_{channel}"
		frappe.publish_realtime(
			event,
			{"session_id": self.session_id, **self.tags, **kwargs},
			user=self.user,
			after_commit=after_commit,
		)

	# --- answer text --------------------------------------------------------

	def stream_text(self, text: str) -> None:
		"""Stream the model's words as it writes them, short of any next-step tags:
		those become buttons under the reply, never text."""
		self.raw_text += text
		visible = next_steps.visible(self.raw_text)
		if len(visible) <= len(self.visible_text):
			return
		chunk, self.visible_text = visible[len(self.visible_text) :], visible
		if self.is_save_due:
			# the whole text, which fills in what a chat that reloaded since the last save missed
			self.emit("stream", chunk=visible, replace=True)
			self.save_live_turn()
		else:
			self.emit("stream", chunk=chunk)

	def stream_reasoning(self, step: dict, text: str) -> None:
		"""Stream the model's reasoning into its running thinking step."""
		step["text"] = (step.get("text") or "") + text
		if self.is_save_due:
			self.publish_step(step)
		else:
			self.emit("stream", chunk=text, kind="reasoning")

	def clear_text(self) -> None:
		"""Take the streamed text off the screen, before a retry sends it again."""
		if self.raw_text:
			self.raw_text = self.visible_text = ""
			self.emit("stream", chunk="", replace=True)

	def add_narration(self, note: str) -> None:
		"""Fix a round's narration in the timeline, so the next round streams afresh."""
		self.raw_text = self.visible_text = ""
		self.add_step("text", status="done", text=note)

	# --- timeline -----------------------------------------------------------

	def add_step(self, kind: str, **fields) -> dict:
		"""Append one timeline entry and stream it. Steps are upserted client-side by
		id, so a running step is finished by re-emitting the same entry."""
		step = {"id": len(self.steps), "kind": kind, **fields}
		self.steps.append(step)
		self.publish_step(step)
		return step

	def finish_step(self, step: dict | None, started: float | None = None, **fields) -> None:
		if step is None:
			return
		step["status"] = "done"
		if started is not None:
			step["ms"] = round((time.monotonic() - started) * 1000)
		step.update(fields)
		self.publish_step(step)

	def publish_step(self, step: dict) -> None:
		self.emit("step", **step)
		self.save_live_turn()

	def save_live_turn(self) -> None:
		"""Keep the timeline and the text so far where a chat that reloads mid-turn
		finds them (AISession.live_turn)."""
		if self.session_id:
			AISession.save_live_turn(self.session_id, {"steps": self.timeline, "text": self.visible_text})
			self.saved_at = time.monotonic()

	@property
	def is_save_due(self) -> bool:
		return bool(self.session_id) and time.monotonic() - self.saved_at >= LIVE_SAVE_SECONDS

	def finish_running_steps(self) -> None:
		"""A stopped or failed turn leaves no step spinning on the saved message."""
		for step in self.steps:
			if step.get("status") == "running":
				self.finish_step(step)

	@property
	def timeline_metadata(self) -> dict:
		"""The steps to save on the turn's message, so a reload shows them."""
		return {"steps": timeline} if (timeline := self.timeline) else {}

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

	def begin_activity(self, tool_name: str, running: str, done: str) -> dict:
		"""A running tool step, and the line finish_step swaps in when it ends."""
		entry = self.add_step("tool", tool=tool_name, summary=running, status="running")
		self.step_starts[entry["id"]] = time.monotonic()
		self.step_done_summaries[entry["id"]] = done
		self.activity = entry
		return entry

	def set_done_summary(self, summary: str) -> None:
		"""For a handler whose result decides the step's line: "Prepared for About: …"."""
		if self.activity:
			self.step_done_summaries[self.activity["id"]] = summary

	def end_activity(self, entry: dict | None) -> None:
		if entry is None:
			return
		self.activity = None
		self.finish_step(
			entry,
			started=self.step_starts.pop(entry["id"], None),
			summary=self.step_done_summaries.pop(entry["id"], entry.get("summary")),
		)
