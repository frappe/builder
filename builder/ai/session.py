import json

import frappe
from frappe import _
from frappe.utils import cint

from builder.ai import locks
from builder.ai.attachments import TurnImages
from builder.ai.documents import TurnDocuments
from builder.ai.turn_state import TurnState

# How far back to look for a session worth reopening. Deep enough to see past a
# run of empty "New chat" sessions, shallow enough to stay one small query.
RECENT_SESSION_SCAN = 20


class AISession:
	DOCTYPE = "Builder AI Session"
	MESSAGE_DOCTYPE = "Builder AI Message"
	PAGE_DOCTYPE = "Builder AI Session Page"
	CONTEXT_WINDOW = 10  # rows the page-generation step replays; its history is not cached
	# Characters of prior chat replayed to the agent: every session today fits (largest 73k,
	# p90 24k), so nothing is lost and the replayed history only grows at its end, which keeps
	# system + history one cached prefix from turn to turn.
	HISTORY_CHARS = 60_000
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
	def on_page(cls, page_id: str, user: str | None = None) -> dict:
		"""Filters for a user's chats on a page: one is on every page it was used on
		or changed, not only the one it started on."""
		user = user or frappe.session.user
		listed = frappe.get_all(
			cls.PAGE_DOCTYPE, {"page": page_id, "parenttype": cls.DOCTYPE}, pluck="parent"
		)
		started = frappe.get_all(cls.DOCTYPE, {"page": page_id, "session_user": user}, pluck="name")
		return {"name": ["in", list({*listed, *started}) or [""]], "session_user": user}

	@classmethod
	def can_open(cls, session_id: str, page_id: str) -> bool:
		doc = frappe.db.exists(cls.DOCTYPE, session_id) and frappe.get_doc(cls.DOCTYPE, session_id)
		return bool(doc) and doc.session_user == frappe.session.user and cls(doc).touches(page_id)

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
	def get(cls, session_id: str, page_id: str | None = None, user: str | None = None):
		user = user or frappe.session.user
		if not frappe.db.exists(cls.DOCTYPE, session_id):
			frappe.throw(_("AI session not found"))
		doc = frappe.get_doc(cls.DOCTYPE, session_id)
		if doc.session_user != user:
			frappe.throw(_("You do not have access to this AI session"))
		session = cls(doc)
		if page_id and not session.touches(page_id):
			frappe.throw(_("AI session does not belong to this page"))
		return session

	@classmethod
	def try_append_message(cls, session_id: str | None, role: str, content: str, **kwargs) -> str | None:
		if session_id and frappe.db.exists(cls.DOCTYPE, session_id):
			return cls(frappe.get_doc(cls.DOCTYPE, session_id)).append_message(role, content, **kwargs)
		return None

	@classmethod
	def build_context_messages_from_id(
		cls,
		session_id: str | None,
		include_images: bool = False,
		prompt: str | None = None,
		newest_rows: int | None = None,
	) -> list[dict]:
		if not session_id or not frappe.db.exists(cls.DOCTYPE, session_id):
			return []
		session = cls(frappe.get_doc(cls.DOCTYPE, session_id))
		return session.build_context_messages(include_images, prompt, newest_rows)

	# --- properties -------------------------------------------------------

	@property
	def name(self):
		return self._doc.name

	@property
	def page(self):
		return self._doc.page

	def touches(self, page_id: str) -> bool:
		return self._doc.page == page_id or self.lists(page_id)

	def lists(self, page_id: str) -> bool:
		return any(row.page == page_id for row in self._doc.pages)

	def add_pages(self, *page_ids: str) -> None:
		"""Record pages this chat changed or was used on, so each of them lists it."""
		for page_id in dict.fromkeys(page for page in page_ids if page):
			if not self.lists(page_id):
				self._doc.append("pages", {"page": page_id}).db_insert()

	def move_to(self, page_id: str) -> None:
		"""The chat goes on from another page: it lives there now, and both pages list it.
		Its page is where the server's own turns (a build, a resume) report back."""
		if not page_id or self._doc.page == page_id:
			return
		self.add_pages(self._doc.page, page_id)
		self._doc.page = page_id
		frappe.db.set_value(self.DOCTYPE, self._doc.name, "page", page_id, update_modified=False)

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

	def build_context_messages(
		self, include_images: bool = False, prompt: str | None = None, newest_rows: int | None = None
	) -> list[dict]:
		"""Return the prior chat as proper role-tagged messages: all of it within
		history_chars(), else the newest `newest_rows` rows.

		Excludes the current-turn user message `prompt` (the agent loop appends a
		fresh one; see without_prompt) and transient chatter (running/error/cancelled
		turns). Durable status notes — e.g. the outcome of a confirmed action — stay
		in, so the model knows on later turns what was actually applied.

		With include_images (vision consumers only), the newest attached images
		ride their user turns again: a reference design pasted turns ago must
		stay visible to the model — the message text alone loses it. Attached
		documents ride theirs for every model, within a budget of their own."""
		# one statement, so the rows are one snapshot; name orders rows migrated with equal times
		rows = frappe.db.get_all(
			self.MESSAGE_DOCTYPE,
			filters={"session": self._doc.name},
			fields=["role", "content", "message_type", "status", "metadata_json"],
			order_by="creation asc, name asc",
			limit_page_length=0,
		)
		rows = [r for r in self.without_prompt(rows, prompt) if self.replays(r)]
		texts = [self.row_text(r) for r in rows]
		start, trimmed = self.history_start(rows, texts, newest_rows)
		history, texts = rows[start:], texts[start:]
		replay_images = self.images_to_replay(history) if include_images else {}
		replay_documents = self.documents_to_replay(history)
		out: list[dict] = self.left_out(start) if trimmed else []
		page_before = None  # the page of the latest replayed user row that has one
		for i, (r, content) in enumerate(zip(history, texts, strict=True)):
			role = r["role"]
			if role == "user" and (page := self.sent_page(r.get("metadata_json"))):
				content, page_before = self.sent_from(content, page, page_before), page
			parts = replay_documents.get(i, []) + (replay_images[i].parts() if i in replay_images else [])
			if parts:
				out.append({"role": role, "content": [{"type": "text", "text": content}, *parts]})
				continue
			out.append({"role": role, "content": content})
		return out

	@staticmethod
	def replays(row: dict) -> bool:
		"""Chat text worth replaying: not a turn still running, failed or cancelled."""
		return (
			bool((row.get("content") or "").strip())
			and row.get("role") in ("user", "assistant")
			and row.get("status") not in ("running", "error", "cancelled")
		)

	def row_text(self, row: dict) -> str:
		"""A row's text as the model reads it again: a reply with what its metadata adds."""
		content = (row.get("content") or "").strip()
		if row.get("role") != "assistant":
			return content
		# A proposed plan is persisted as just its headline (its sections and
		# palette live in metadata, which the chat UI renders separately). Without
		# them here, the model sees only a one-line headline — it can't tell it
		# already proposed a full plan, so on approval it re-proposes instead of
		# building. Restore the full plan so both the model and the downstream
		# generator see what was proposed and approved.
		if row.get("status") == "plan_summary":
			content = self.plan_context_content(content, row.get("metadata_json"))
		content = self.sources_context_content(content, row.get("metadata_json"))
		return self.suggestions_context_content(content, row.get("metadata_json"))

	def history_start(self, rows: list[dict], texts: list[str], newest_rows: int | None) -> tuple[int, bool]:
		"""The first row to replay, and whether the budget cut rows (said so in the history)."""
		if newest_rows:
			return max(0, len(rows) - newest_rows), False
		if not (budget := self.history_chars()):
			return max(0, len(rows) - self.CONTEXT_WINDOW), False
		start = self.budget_start(rows, [len(text) for text in texts], budget)
		return start, start > 0

	@classmethod
	def history_chars(cls) -> int:
		"""The replay budget; site config builder_ai_history_chars overrides it, and 0 turns it off
		across a bench without a restart."""
		chars = frappe.conf.get("builder_ai_history_chars")
		return cls.HISTORY_CHARS if chars is None else cint(chars)

	@staticmethod
	def budget_start(rows: list[dict], sizes: list[int], budget: int) -> int:
		"""Where replay starts: at the earliest cut point whose tail fits `budget`. Cut points are
		fixed from the oldest row on, each the first user row once half a budget has passed since
		the one before, so the start only moves in half-budget jumps and in between the replayed
		history grows at its end alone, which keeps it a cached prefix. A run of a whole budget
		with no user row in it (cards approved one after another) is cut at any row, so the
		budget still bounds it."""
		cuts, since = [0], 0
		for i, size in enumerate(sizes):
			if since >= budget or (since >= budget // 2 and rows[i]["role"] == "user"):
				cuts.append(i)
				since = 0
			since += size
		return next((cut for cut in cuts if sum(sizes[cut:]) <= budget), cuts[-1])

	@staticmethod
	def left_out(count: int) -> list[dict]:
		return [
			{"role": "user", "content": f"[{count} earlier messages left out]"},
			{"role": "assistant", "content": "Understood."},
		]

	@staticmethod
	def without_prompt(rows: list[dict], prompt: str | None) -> list[dict]:
		"""Rows in order, less the turn's own prompt: the newest user row saying `prompt`. A turn
		the server started (a build, a resume) saved no prompt, so the reply or outcome before it
		stays in. Without a prompt, the newest row is taken to be it, as before."""
		if prompt is None:
			return rows[:-1]
		for i in range(len(rows) - 1, -1, -1):
			if rows[i].get("role") == "user" and (rows[i].get("content") or "").strip() == prompt.strip():
				return rows[:i] + rows[i + 1 :]
		return rows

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

	@staticmethod
	def sent_page(metadata_json: str | None) -> dict | None:
		"""The page a user message was sent from, if it kept one (notes and older rows don't)."""
		page = AISession.load_metadata(metadata_json).get("page")
		return page if isinstance(page, dict) and page.get("page_id") else None

	@staticmethod
	def sent_from(content: str, page: dict, before: dict | None) -> str:
		"""A message says which page it was sent from where the chat arrives on one, and where it
		moved on to another: its "this page" meant that one. The note rests on this row and the
		ones before it, never on where the chat is now, so an old message replays the same on
		every turn."""
		if before is None:
			note = f"[Sent from the page '{page.get('title')}' ({page.get('route')}), id {page['page_id']}]"
		elif before["page_id"] != page["page_id"]:
			note = (
				f"[The chat moved here from the page '{before.get('title')}' ({before.get('route')}) to the "
				f"page '{page.get('title')}' ({page.get('route')}), id {page['page_id']}]"
			)
		else:
			return content
		return f"{note}\n{content}"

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

	@staticmethod
	def suggestions_context_content(reply: str, metadata_json: str | None) -> str:
		"""The reply plus the next steps it offered. They are cut out of the stored reply and
		shown as buttons, so without them "do all 3" points at nothing."""
		steps = AISession.load_metadata(metadata_json).get("suggestions") or []
		return f"{reply}\n\n[Next steps you offered: {'; '.join(steps)}]" if steps else reply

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

	@staticmethod
	def end_run(session_id: str, token: str | None) -> None:
		locks.release(locks.session_key(session_id), token)

	@classmethod
	def is_session_running(cls, session_id: str) -> bool:
		"""A turn holds the session's lock and its job is alive: a dead job's lock is freed here."""
		return bool(session_id) and TurnState.status(session_id) == "running"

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
