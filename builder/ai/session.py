import json

import frappe
from frappe import _

from builder.ai import locks
from builder.ai.attachments import TurnImages
from builder.ai.documents import TurnDocuments

# How far back to look for a session worth reopening. Deep enough to see past a
# run of empty "New chat" sessions, shallow enough to stay one small query.
RECENT_SESSION_SCAN = 20

# A chat's home is the place it lives, as "<kind>:<name>" or a bare "<kind>". Builder has
# the "page" and "dashboard" kinds. A plugin's kind is its name, as "<publisher>/<plugin>".
PAGE_KIND = "page"

# A turn that ended on one of these statuses wrote no reply, only a status line for the chat, which stays out
# of the replay. The message it was answering says so instead (AISession.no_reply_note).
NO_REPLY_NOTES = {
	"running": "[This message got no reply: the turn failed.]",
	"error": "[This message got no reply: the turn failed.]",
	"cancelled": "[This message got no reply: the user stopped the turn.]",
}


def home_kind(home: str) -> str:
	return home.partition(":")[0]


def page_home(page_id: str) -> str:
	return f"{PAGE_KIND}:{page_id}"


def page_of(home: str | None) -> str | None:
	"""The page a home is on, or None for a home of another kind."""
	kind, _, name = (home or "").partition(":")
	return name if kind == PAGE_KIND else None


class AISession:
	DOCTYPE = "Builder AI Session"
	MESSAGE_DOCTYPE = "Builder AI Message"
	CONTEXT_WINDOW = 10  # how many prior turns to feed back to the model
	# Newest attached images re-shown to a vision model: a message's twelve images, so "like the tenth
	# one" still works on the next turn.
	IMAGE_REPLAY_LIMIT = 12
	# Characters of the newest attached documents' text re-shown to every model: one or two documents
	# whole (about 10k tokens), the rest by their label alone.
	DOCUMENT_REPLAY_CHARS = 40_000

	def __init__(self, doc):
		self._doc = doc

	# --- factories --------------------------------------------------------

	@classmethod
	def last_used(cls, filters: dict) -> str | None:
		"""The most recent session that was actually TALKED to, else the most recent
		one at all. A session is stamped with last_interaction_on the moment it is
		created, so an untouched 'New chat' outranks the conversation it was opened
		beside — and reopening the page landed on the empty one, with the real chat
		looking lost. Having messages is what makes a session worth returning to."""
		recent = frappe.db.get_all(
			cls.DOCTYPE,
			{**filters, "status": "Active"},
			"name",
			order_by="last_interaction_on desc, modified desc",
			limit=RECENT_SESSION_SCAN,
			pluck="name",
		)
		if not recent:
			return None
		spoken = set(
			frappe.db.get_all(
				cls.MESSAGE_DOCTYPE, {"session": ["in", recent]}, "session", distinct=True, pluck="session"
			)
		)
		return next((name for name in recent if name in spoken), recent[0])

	@classmethod
	def can_open(cls, session_id: str) -> bool:
		"""A user's chats are global: each one opens from any home."""
		return frappe.db.get_value(cls.DOCTYPE, session_id, "session_user") == frappe.session.user

	@classmethod
	def delete_home(cls, home: str) -> None:
		"""Every user's chats that live at the home go. A chat that went on elsewhere lives
		there now, and stays."""
		for session in frappe.get_all(cls.DOCTYPE, {"home": home}, pluck="name"):
			frappe.delete_doc(cls.DOCTYPE, session, ignore_missing=True, ignore_permissions=True)

	@classmethod
	def create(cls, values: dict, model: str | None = None):
		"""Insert a fresh Active session. A chat gets one with its first message."""
		doc = frappe.get_doc(
			{
				"doctype": cls.DOCTYPE,
				"session_user": frappe.session.user,
				**values,
				"status": "Active",
				"selected_model": model or "",
				"last_interaction_on": frappe.utils.now_datetime(),
			}
		).insert(ignore_permissions=True)
		return cls(doc)

	@classmethod
	def get(cls, session_id: str, user: str | None = None):
		user = user or frappe.session.user
		if not frappe.db.exists(cls.DOCTYPE, session_id):
			frappe.throw(_("AI session not found"))
		doc = frappe.get_doc(cls.DOCTYPE, session_id)
		if doc.session_user != user:
			frappe.throw(_("You do not have access to this AI session"))
		return cls(doc)

	@classmethod
	def try_append_message(cls, session_id: str | None, role: str, content: str, **kwargs) -> str | None:
		if session_id and frappe.db.exists(cls.DOCTYPE, session_id):
			return cls(frappe.get_doc(cls.DOCTYPE, session_id)).append_message(role, content, **kwargs)
		return None

	@classmethod
	def build_context_messages_from_id(
		cls, session_id: str | None, include_images: bool = False
	) -> list[dict]:
		if not session_id or not frappe.db.exists(cls.DOCTYPE, session_id):
			return []
		return cls(frappe.get_doc(cls.DOCTYPE, session_id)).build_context_messages(include_images)

	# --- properties -------------------------------------------------------

	@property
	def name(self):
		return self._doc.name

	@property
	def home(self) -> str:
		return self._doc.home

	@property
	def page(self) -> str | None:
		return page_of(self._doc.home)

	def move_to(self, home: str) -> None:
		"""The chat goes on from another place, and lives there now. Its home is where the
		server's own turns (a build, a resume) report, and which screen opens it first."""
		if self._doc.home == home:
			return
		self._doc.home = home
		frappe.db.set_value(self.DOCTYPE, self._doc.name, "home", home, update_modified=False)

	@property
	def selected_model(self):
		return self._doc.selected_model

	@property
	def last_task_type(self):
		return self._doc.last_task_type

	# --- message read -----------------------------------------------------

	@staticmethod
	def load_metadata(metadata_json: str | None) -> dict:
		"""Parse a metadata_json column into a dict, tolerating null/blank/malformed input."""
		try:
			meta = json.loads(metadata_json) if metadata_json else {}
		except (json.JSONDecodeError, TypeError):
			meta = {}
		return meta if isinstance(meta, dict) else {}

	@classmethod
	def plugins_written(cls, session_id: str | None) -> list[str]:
		"""Every plugin this conversation's replies wrote, oldest first."""
		if not session_id:
			return []
		rows = frappe.db.get_all(
			cls.MESSAGE_DOCTYPE,
			filters={"session": session_id, "role": "assistant", "metadata_json": ["like", '%"plugins"%']},
			pluck="metadata_json",
			order_by="creation asc",
		)
		written = [plugin for row in rows for plugin in cls.load_metadata(row).get("plugins") or []]
		return list(dict.fromkeys(written))

	@classmethod
	def skills_behind_open_card(cls, session_id: str | None) -> list[str]:
		"""The skills in context when the conversation's latest reply, a card, was asked: a
		flow that spans turns (the personal-site interview) needs its guide on the answer."""
		if not session_id:
			return []
		row = frappe.db.get_value(
			cls.MESSAGE_DOCTYPE,
			{"session": session_id, "role": "assistant"},
			["message_type", "metadata_json"],
			order_by="creation desc",
			as_dict=True,
		)
		if not row or row.message_type != "clarification":
			return []
		return cls.load_metadata(row.metadata_json).get("skills") or []

	@classmethod
	def page_mark(cls, session_id: str | None, page_id: str | None) -> str | None:
		"""How this conversation last left the page (markup.page_mark), or None when it
		never worked on it."""
		if not (session_id and page_id):
			return None
		rows = frappe.db.get_all(
			cls.MESSAGE_DOCTYPE,
			filters=[["session", "=", session_id], ["metadata_json", "like", f'%"pageMarks":%"{page_id}"%']],
			pluck="metadata_json",
			order_by="creation desc",
			limit_page_length=5,
		)
		marks = (cls.load_metadata(row).get("pageMarks") or {} for row in rows)
		return next((mark[page_id] for mark in marks if page_id in mark), None)

	@classmethod
	def latest_turn_metadata(cls, session_id: str) -> dict:
		"""What the user's latest message was sent with: editor theme, thinking effort."""
		metadata_json = frappe.db.get_value(
			cls.MESSAGE_DOCTYPE,
			{"session": session_id, "role": "user"},
			"metadata_json",
			order_by="creation desc",
		)
		return cls.load_metadata(metadata_json)

	@classmethod
	def last_working_page(cls, session_id: str | None) -> dict | None:
		"""The page the latest reply of a dashboard chat worked on, if any."""
		if not session_id:
			return None
		metadata_json = frappe.db.get_value(
			cls.MESSAGE_DOCTYPE,
			{"session": session_id, "role": "assistant"},
			"metadata_json",
			order_by="creation desc",
		)
		return cls.load_metadata(metadata_json).get("workingPage")

	@staticmethod
	def row_to_message(row: dict) -> dict:
		"""Reshape a Builder AI Message DB row into the ChatMessage dict shape
		the frontend renders."""
		metadata = AISession.load_metadata(row.get("metadata_json"))
		# a document's text is for the model's replay; the chat shows its chip
		for document in metadata.get("attachedDocuments") or []:
			if isinstance(document, dict):
				document.pop("text", None)
		# `status` lives in its own column for queryability; surface it in the
		# returned metadata dict so callers see the same shape as before.
		if row.get("status"):
			metadata["status"] = row["status"]
		return {
			"id": row.get("name"),
			"role": row.get("role"),
			"content": row.get("content") or "",
			"message_type": row.get("message_type"),
			"task_type": row.get("task_type") or None,
			"block_id": row.get("block_id") or None,
			"created_at": str(row.get("creation")) if row.get("creation") else None,
			"metadata": metadata,
		}

	_FIELDS = (
		"name",
		"role",
		"content",
		"message_type",
		"task_type",
		"block_id",
		"status",
		"metadata_json",
		"creation",
	)

	def get_messages(self) -> list[dict]:
		"""Return ALL messages for this session in chronological order, shaped
		for the frontend's ChatMessage interface."""
		rows = frappe.db.get_all(
			self.MESSAGE_DOCTYPE,
			filters={"session": self._doc.name},
			fields=list(self._FIELDS),
			order_by="creation asc",
			limit_page_length=0,
		)
		return [self.row_to_message(r) for r in rows]

	def build_context_messages(self, include_images: bool = False) -> list[dict]:
		"""Return the last N prior turns as proper role-tagged messages.

		Excludes the current-turn user message (the agent loop appends a fresh
		one) and transient chatter (running/error/cancelled turns), whose message
		says instead that it got no reply (no_reply_note). Durable
		status notes — e.g. the outcome of a confirmed action — stay in, so the
		model knows on later turns what was actually applied.

		With include_images (vision consumers only), the newest attached images
		ride their user turns again: a reference design pasted turns ago must
		stay visible to the model — the message text alone loses it. Attached
		documents ride theirs for every model, within a budget of their own."""
		# Fetch one extra (the current user message) and drop it.
		rows = frappe.db.get_all(
			self.MESSAGE_DOCTYPE,
			filters={"session": self._doc.name},
			fields=["role", "content", "message_type", "status", "metadata_json"],
			order_by="creation desc",
			limit_page_length=self.CONTEXT_WINDOW + 1,
		)
		# Skip the most recent row (current user msg) and reverse to chrono order.
		history = list(reversed(rows[1:])) if rows else []
		replay_images = self.images_to_replay(history) if include_images else {}
		replay_documents = self.documents_to_replay(history)
		out: list[dict] = []
		for i, r in enumerate(history):
			content = (r.get("content") or "").strip()
			role = r.get("role")
			if not content or role not in ("user", "assistant"):
				continue
			if r.get("status") in NO_REPLY_NOTES:
				continue
			# A proposed plan is persisted as just its headline (its sections and
			# palette live in metadata, which the chat UI renders separately). Without
			# them here, the model sees only a one-line headline — it can't tell it
			# already proposed a full plan, so on approval it re-proposes instead of
			# building. Restore the full plan so both the model and the downstream
			# generator see what was proposed and approved.
			if role == "assistant" and r.get("status") == "plan_summary":
				content = self.plan_context_content(content, r.get("metadata_json"))
			if role == "assistant":
				content = self.sources_context_content(content, r.get("metadata_json"))
			if role == "user":
				content = self.sent_from(content, r.get("metadata_json")) + self.no_reply_note(history, i)
			parts = replay_documents.get(i, []) + (replay_images[i].parts() if i in replay_images else [])
			if parts:
				out.append({"role": role, "content": [{"type": "text", "text": content}, *parts]})
				continue
			out.append({"role": role, "content": content})
		return out

	def images_to_replay(self, history: list[dict]) -> dict[int, TurnImages]:
		"""The newest user turns' attachments to re-show, by row index, bounded so a
		long session doesn't resend its whole image history."""
		picked: dict[int, TurnImages] = {}
		budget = self.IMAGE_REPLAY_LIMIT
		for i in range(len(history) - 1, -1, -1):
			if budget <= 0:
				break
			if history[i].get("role") != "user":
				continue
			if images := TurnImages.from_metadata(self.load_metadata(history[i].get("metadata_json"))):
				picked[i] = images.first(budget)
				budget -= len(picked[i])
		return picked

	def documents_to_replay(self, history: list[dict]) -> dict[int, list[dict]]:
		"""The newest user turns' documents as content parts, by row index: their text while
		DOCUMENT_REPLAY_CHARS lasts, newest first, and past it their labels, so the model still
		knows they were sent and where they are saved."""
		picked: dict[int, list[dict]] = {}
		budget = self.DOCUMENT_REPLAY_CHARS
		for i in range(len(history) - 1, -1, -1):
			if history[i].get("role") != "user":
				continue
			if documents := TurnDocuments.from_metadata(self.load_metadata(history[i].get("metadata_json"))):
				picked[i] = documents.parts(budget)
				budget -= min(budget, documents.chars())
		return picked

	def sent_from(self, content: str, metadata_json: str | None) -> str:
		"""A message sent from another page says so: its "this page" meant that one."""
		page = self.load_metadata(metadata_json).get("page") or {}
		if not page.get("page_id") or page["page_id"] == self.page:
			return content
		return f"[Sent from the page '{page.get('title')}' ({page.get('route')}), id {page['page_id']}]\n{content}"

	def no_reply_note(self, history: list[dict], i: int) -> str:
		"""A note on the message at `i` when its turn failed or was stopped before replying. Without it the
		model reads the next message as a follow-up to an answer it never gave. Only the row right after it
		counts, since a note sent mid-turn sits between a message and its reply. A turn that died without
		a row gets no note: its message runs on into the next, with no reply between them."""
		after = history[i + 1].get("status") if i + 1 < len(history) else None
		return f"\n\n{NO_REPLY_NOTES[after]}" if after in NO_REPLY_NOTES else ""

	@staticmethod
	def plan_context_content(headline: str, metadata_json: str | None) -> str:
		"""Reconstruct a proposed plan's full text (headline + sections + palette)
		from its stored metadata, for replay into the model's context."""
		meta = AISession.load_metadata(metadata_json)
		sections = [str(s).strip() for s in (meta.get("sections") or []) if str(s).strip()]
		palette = (meta.get("palette") or "").strip()
		lines = [headline]
		if sections:
			lines.append("Sections:")
			lines.extend(f"- {s}" for s in sections)
		if palette:
			lines.append(f"Palette: {palette}")
		return "\n".join(lines)

	@staticmethod
	def sources_context_content(reply: str, metadata_json: str | None) -> str:
		"""The reply plus the addresses its turn read. Only the reply is stored as content,
		so without them a follow-up ("now add the rest") guesses at URLs again."""
		sources = AISession.load_metadata(metadata_json).get("sources") or []
		reads = [
			s["url"] + (f" fields={','.join(s['fields'])}" if s.get("fields") else "")
			for s in sources
			if s.get("url")
		]
		return f"{reply}\n\n[read_url answered: {'; '.join(reads)}]" if reads else reply

	# --- message write ----------------------------------------------------

	def append_message(
		self,
		role: str,
		content: str,
		*,
		message_type: str = "chat",
		task_type: str | None = None,
		block_id: str | None = None,
		metadata: dict | None = None,
	):
		metadata = metadata or {}
		# Hoist status to its own column for cheap filtered queries; keep
		# everything else in metadata_json.
		status = ""
		meta_clean: dict = {}
		if isinstance(metadata, dict):
			status = (metadata.get("status") or "").strip()
			meta_clean = {k: v for k, v in metadata.items() if k != "status"}

		msg = frappe.get_doc(
			{
				"doctype": self.MESSAGE_DOCTYPE,
				"session": self._doc.name,
				"role": role,
				"content": content,
				"message_type": message_type,
				"status": status,
				"task_type": task_type or "",
				"block_id": block_id or "",
				"metadata_json": json.dumps(meta_clean, separators=(",", ":")) if meta_clean else "",
			}
		).insert(ignore_permissions=True)

		# Touch the parent's bookkeeping fields atomically (no full re-save).
		updates: dict = {"last_interaction_on": frappe.utils.now_datetime()}
		if task_type:
			updates["last_task_type"] = task_type
		frappe.db.set_value(self.DOCTYPE, self._doc.name, updates, update_modified=False)
		return msg.name

	@classmethod
	def answer_card(cls, message_id: str, status: str, metadata: dict) -> None:
		"""Close a confirm card, keeping how it came out on the card itself."""
		frappe.db.set_value(
			cls.MESSAGE_DOCTYPE,
			message_id,
			{"status": status, "metadata_json": json.dumps(metadata, separators=(",", ":"))},
		)

	def update_last_assistant_metadata(self, extra_metadata: dict):
		"""Merge extra_metadata into the most recent assistant message's
		metadata_json. One-row UPDATE, no read-modify-write of a giant blob.
		A confirm card the turn left after its reply is not that message."""
		row = frappe.db.get_value(
			self.MESSAGE_DOCTYPE,
			{"session": self._doc.name, "role": "assistant", "status": ("!=", "pending_action")},
			["name", "metadata_json"],
			order_by="creation desc",
			as_dict=True,
		)
		if not row:
			return
		meta = self.load_metadata(row.metadata_json)
		meta.update(extra_metadata or {})
		frappe.db.set_value(
			self.MESSAGE_DOCTYPE,
			row.name,
			"metadata_json",
			json.dumps(meta, separators=(",", ":")),
			update_modified=False,
		)

	# --- run lock (one turn per session at a time) -------------------------
	# Redis NX+TTL via builder.ai.locks: atomic (the old is_running DB flag was a
	# check-then-set race) and self-healing — a crashed worker's lock expires
	# instead of bricking the session until someone edits the row.

	@staticmethod
	def start_run(session_id: str, ttl: int = locks.SESSION_LOCK_TTL) -> str | None:
		"""Try to claim this session's turn slot. Returns the release token, or None
		when another turn is still running."""
		return locks.acquire(locks.session_key(session_id), ttl)

	@classmethod
	def end_run(cls, session_id: str, token: str | None) -> None:
		frappe.cache.delete_value(cls.live_turn_key(session_id))
		locks.release(locks.session_key(session_id), token)

	# --- the live turn (the running turn so far, for a chat that reloads) ---

	@staticmethod
	def live_turn_key(session_id: str) -> str:
		return f"builder_ai_live_turn:{session_id}"

	@classmethod
	def save_live_turn(cls, session_id: str, turn: dict) -> None:
		frappe.cache.set_value(cls.live_turn_key(session_id), turn, expires_in_sec=locks.SESSION_LOCK_TTL)

	@classmethod
	def live_turn(cls, session_id: str) -> dict:
		"""The running turn so far: {"steps": [...], "text": "..."}. Written by the job and
		read by a web request, so skip the per-request local cache."""
		return frappe.cache.get_value(cls.live_turn_key(session_id), use_local_cache=False) or {}

	@classmethod
	def is_session_running(cls, session_id: str) -> bool:
		return bool(session_id) and locks.held(locks.session_key(session_id))

	# --- notes (what the user sends while a turn runs) ---------------------

	@staticmethod
	def notes_key(session_id: str) -> str:
		return f"builder_ai_notes:{session_id}"

	@classmethod
	def queue_note(cls, session_id: str, text: str) -> None:
		frappe.cache.rpush(cls.notes_key(session_id), text)

	@classmethod
	def pop_notes(cls, session_id: str | None) -> list[str]:
		"""Queued notes, oldest first. Popped one by one, so a note sent mid-drain
		waits for the next round instead of being lost."""
		if not session_id:
			return []
		frappe.cache.delete_value(cls.notes_now_key(session_id))
		notes = []
		while note := frappe.cache.lpop(cls.notes_key(session_id)):
			notes.append(note.decode())
		return notes

	@classmethod
	def clear_notes(cls, session_id: str | None) -> None:
		if session_id:
			frappe.cache.delete_value([cls.notes_key(session_id), cls.notes_now_key(session_id)])

	@staticmethod
	def notes_now_key(session_id: str) -> str:
		return f"builder_ai_notes_now:{session_id}"

	@classmethod
	def send_notes_now(cls, session_id: str) -> None:
		"""Ask the running turn to drop the step it is on and read its notes straight away."""
		frappe.cache.set_value(cls.notes_now_key(session_id), 1, expires_in_sec=locks.SESSION_LOCK_TTL)

	@classmethod
	def notes_wanted_now(cls, session_id: str | None) -> bool:
		# set from a web worker and read from the job, so skip the per-request local cache
		return bool(session_id) and bool(
			frappe.cache.get_value(cls.notes_now_key(session_id), use_local_cache=False)
		)

	# --- lifecycle --------------------------------------------------------

	def truncate_from_turn(self, message_id: str):
		"""Delete the turn that produced `message_id` and everything after it: the
		assistant message, its triggering user prompt, and all later messages. Used by
		the chat "revert" action to rewind the conversation alongside the page."""
		target = frappe.db.get_value(
			self.MESSAGE_DOCTYPE, {"name": message_id, "session": self._doc.name}, "creation"
		)
		if not target:
			return
		# The prompt that started this turn is the most recent user message at/before
		# the assistant reply; deleting from there removes the whole exchange.
		user_creation = frappe.db.get_value(
			self.MESSAGE_DOCTYPE,
			{"session": self._doc.name, "role": "user", "creation": ["<=", target]},
			"creation",
			order_by="creation desc",
		)
		cutoff = user_creation or target
		frappe.db.delete(self.MESSAGE_DOCTYPE, {"session": self._doc.name, "creation": [">=", cutoff]})
