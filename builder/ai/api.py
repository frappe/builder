"""Whitelisted endpoints for Builder AI.

A single conversational entry point — `run` — drives the unified agent loop for
everything (generation, editing, scripts, clarification). The remaining
endpoints are flow-agnostic session/model helpers.
"""

import logging
import math

import frappe
from frappe import _
from frappe.utils.telemetry import capture

from builder.ai.agent.page_changes import page_row
from builder.ai.attachments import TurnImages
from builder.ai.discovery import Discovery
from builder.ai.documents import TurnDocuments
from builder.ai.llm import Effort, resolve_api_key, route, settings_api_key
from builder.ai.models import GatewayListing, ModelRegistry, fetch_credits
from builder.ai.presets import get_site_ai_key
from builder.ai.session import AISession
from builder.ai.turns import TurnQueue
from builder.utils import has_page_write

logger = frappe.logger("builder.ai.api")
logger.setLevel(logging.INFO)


@frappe.whitelist()
@has_page_write()
def run(
	prompt: str,
	page_id: str,
	model: str | None = None,
	session_id: str | None = None,
	selected_block_ids: list | None = None,
	images: list | None = None,
	selected_block_context: list | None = None,
	display_text: str | None = None,
	canvas_theme: str | None = None,
	effort: str | None = None,
	documents: list | None = None,
):
	"""Single entry point: run the agent for one user turn of the in-editor chat.

	The server edits the page authoritatively from draft_blocks and mirrors the
	accepted ops to the canvas.
	"""
	logger.info(f"run: page_id={page_id}, model={model}, session_id={session_id}")

	attached = TurnImages.from_request(images)
	canvas_theme = canvas_theme if canvas_theme in ("light", "dark") else None

	# Guard concurrency for an established session first — nothing may persist on the
	# busy path. The worker takes the atomic run lock; this check just gives a fast
	# 429 instead of a queued rejection.
	if session_id and AISession.is_session_running(session_id):
		frappe.throw(_("Another AI request is still processing. Please wait."), frappe.TooManyRequestsError)

	resolved_model = ModelRegistry.get_default(model or "openrouter")
	if not ModelRegistry.is_known_model(resolved_model):
		frappe.throw(_("Unknown AI model: {0}").format(resolved_model))
	vision = ModelRegistry.supports_vision(resolved_model)
	if attached and not vision:
		frappe.throw(
			_("{0} can't view images. Pick a vision-capable model or remove the images and video.").format(
				resolved_model
			)
		)
	# Every model reads a document's text; a scanned PDF's pages join the images, which only a vision
	# model is sent.
	docs = TurnDocuments.from_request(documents, vision=vision)
	attached.images.extend(docs.page_images())
	thinking = turn_effort(effort, resolved_model)
	ticket = queue_ticket(resolved_model, thinking, images=len(attached), text=docs.chars())

	# Attached images are one-turn data URIs: saved as site files they gain real URLs
	# that later turns can replay and a generation brief can carry as REFERENCE IMAGE.
	attached.save()
	docs.save()

	if not session_id:
		session_id = AISession.create({"page": page_id}, model).name

	session = AISession.get(session_id, page_id=page_id)
	session.move_to(page_id)
	# each message keeps the page it was sent from, since a chat goes on across pages
	msg_meta: dict = {"selectedBlockContext": selected_block_context or [], "page": page_row(page_id)}
	if canvas_theme:
		msg_meta["canvasTheme"] = canvas_theme
	if thinking.level:
		msg_meta["effort"] = thinking.level
	if attached:
		msg_meta["attachedImages"] = attached.metadata()
	if docs:
		msg_meta["attachedDocuments"] = docs.metadata()
	# A card-composed reply (option tap, form submit) shows as this compact line
	# in the chat; the full labelled text stays the message content for the model.
	if display_text:
		msg_meta["displayText"] = display_text.strip()[:300]
	session.append_message("user", prompt, message_type="chat", task_type="agent", metadata=msg_meta)

	# Background queue (not now=True): a streaming generation can run 30-60s, and
	# now=True would hold this web worker open for the entire stream — exhausting the
	# worker pool under concurrency. Realtime events flow over Redis pub/sub regardless
	# of which process runs the job.
	TurnQueue.enqueue(
		ticket,
		thinking.job_timeout,
		prompt=prompt,
		model=resolved_model,
		user=frappe.session.user,
		page_id=page_id,
		session_id=session_id,
		selected_block_ids=selected_block_ids,
		images=attached.payload(),
		canvas_theme=canvas_theme,
		effort=thinking.level,
		# only when there are any: a worker still on the code before documents takes no such argument
		**({"documents": docs.payload()} if docs else {}),
	)
	capture("builder_ai_used", "builder")
	frappe.local.response.http_status_code = 202
	return {"status": "accepted", "session_id": session_id}


def turn_effort(level: str | None, model: str) -> Effort:
	"""The effort a turn on `model` thinks at: the level picked in the chat, no deeper than the host lets
	a turn paid with the site key go (site_key.max_effort)."""
	from builder.ai.site_key import max_effort

	return Effort(level).at_most(max_effort(resolve_api_key(model)))


def queue_ticket(model: str, thinking: Effort, images: int = 0, text: int = 0) -> str:
	"""The site's ticket for a turn on `model` (builder/ai/turns.py), taken before anything is saved.
	Refused with a message the user reads when the model has no key, the site's allowance for the
	site key is spent or has no room for the turn's `images` and the `text` characters of its documents
	(a turn that can only fail would still hold a worker), or the site already has as many turns queued
	as it may."""
	from builder.ai.site_key import UsageLimitError, ensure_allowance_left

	try:
		# the job resolves its own copy of the key, so the key never sits in the queue
		api_key = resolve_api_key(model)
		held = images + text_as_images(text)
		ensure_allowance_left(api_key, held, model=route(model, api_key)[0])
	except UsageLimitError as e:
		frappe.throw(str(e), UsageLimitError)
	if not (ticket := TurnQueue.claim(thinking.job_timeout)):
		frappe.throw(TurnQueue.busy_message(), frappe.TooManyRequestsError)
	return ticket


def text_as_images(chars: int) -> int:
	"""Documents' text in the image-sized units ensure_allowance_left holds: as many images as its
	tokens, counted as a call counts them (CHARS_PER_TOKEN), would fill, rounded up."""
	from builder.ai.site_key import CHARS_PER_TOKEN, IMAGE_TOKENS

	return math.ceil(chars / CHARS_PER_TOKEN / IMAGE_TOKENS)


def ensure_session_owner(session_id: str) -> None:
	owner = frappe.db.get_value(AISession.DOCTYPE, session_id, "session_user")
	if not owner:
		frappe.throw(_("Session not found"))
	if owner != frappe.session.user and "System Manager" not in frappe.get_roles():
		frappe.throw(_("This chat belongs to another user"), frappe.PermissionError)


@frappe.whitelist()
def confirm_pending_settings(message_id: str, decision: str = "apply", skip: list | None = None):
	"""Apply (or skip) a sensitive action the agent proposed. The privileged write runs
	HERE, on this user-triggered call — never inside the model's turn. Reads the stored
	payload off the pending-action message and dispatches to apply_pending_action.
	`skip` names the rows of a page card the user unticked."""
	from builder.ai.agent.pending import apply_pending_action

	if not message_id or not frappe.db.exists(AISession.MESSAGE_DOCTYPE, message_id):
		frappe.throw(_("Pending action not found"))

	status = lock_card_status(message_id)
	msg = frappe.get_doc(AISession.MESSAGE_DOCTYPE, message_id)
	owner = frappe.db.get_value(AISession.DOCTYPE, msg.session, "session_user")
	if owner != frappe.session.user:
		frappe.throw(_("This action does not belong to you"), frappe.PermissionError)
	if status != "pending_action":
		frappe.throw(_("No pending action on this message"))
	meta = AISession.load_metadata(msg.metadata_json)
	# Page changes check each page's own permission as they apply.
	on_pages = meta.get("kind") == "page_changes"
	if not on_pages and not frappe.has_permission("Builder Settings", "write"):
		frappe.throw(_("You are not permitted to apply this change"), frappe.PermissionError)

	if decision != "apply":
		frappe.db.set_value(AISession.MESSAGE_DOCTYPE, message_id, "status", "action_skipped")
		outcome = "Skipped. Nothing was changed."
		# a page card shows its own outcome, so its status line is for the model only
		answers = {"card": msg.name} if on_pages else None
		AISession.try_append_message(
			msg.session, "assistant", outcome, message_type="status", metadata=answers
		)
		# A page card comes once the turn's work is done; only approved pages it held back go on.
		if on_pages:
			resumed = queue_page_build(msg.session, meta.get("next_builds") or [])
		else:
			resumed = resume_after_action(msg.session, outcome, resume_card(msg, meta), approved=False)
		return {"status": "skipped", "resumed": resumed}

	if on_pages:
		return confirm_page_changes(msg, meta, skip)
	# Answered before the handler runs: creating a DocType commits part-way through, and lets the lock go.
	frappe.db.set_value(AISession.MESSAGE_DOCTYPE, message_id, "status", "action_applied")
	try:
		result = apply_pending_action(meta.get("kind"), meta.get("payload") or {})
	except Exception:
		# that commit kept the answer, so the rollback alone would leave the card answered with
		# nothing to show for it: put it back, and Apply can be tried again
		frappe.db.rollback()
		frappe.db.set_value(AISession.MESSAGE_DOCTYPE, message_id, "status", "pending_action")
		frappe.db.commit()  # nosemgrep
		raise
	# The OUTCOME becomes part of the conversation — visible in the chat after a
	# reload, and context for the agent's next turn (it knows what was applied).
	AISession.try_append_message(msg.session, "assistant", result, message_type="status")
	resumed = resume_after_action(msg.session, result, resume_card(msg, meta))
	return {"status": "applied", "message": result, "resumed": resumed}


def resume_card(msg, meta: dict) -> dict:
	"""The card's metadata for the turn after it. Once the user has written since the card (it
	stays open in another tab), reverting that turn's reply cuts the chat back only to their
	message, so it must not share the card turn's snapshot."""
	asked_since = frappe.db.exists(
		AISession.MESSAGE_DOCTYPE, {"session": msg.session, "role": "user", "creation": (">", msg.creation)}
	)
	return {key: value for key, value in meta.items() if key != "revertMark"} if asked_since else meta


def lock_card_status(message_id: str) -> str | None:
	"""The card's status, locked until this request commits: a second Apply (another tab, a double
	click) waits for the first, then finds the card answered."""
	try:
		return frappe.db.get_value(AISession.MESSAGE_DOCTYPE, message_id, "status", for_update=True)
	except frappe.QueryDeadlockError:
		# Postgres, at REPEATABLE READ, refuses the waiting request a row changed since it began
		# instead of handing it over: start afresh, and read the card as the first Apply left it.
		frappe.db.rollback()
		return frappe.db.get_value(AISession.MESSAGE_DOCTYPE, message_id, "status", for_update=True)


def confirm_page_changes(msg, meta: dict, skip: list | None = None) -> dict:
	"""Apply a page card. Each page's result lands on the card itself, and new pages are
	built next, one turn each, with the chat staying on the page it belongs to."""
	from builder.ai.agent.page_changes import apply_page_changes

	if AISession.is_session_running(msg.session):
		frappe.throw(_("Bob is still working. Apply this once the current reply is done."))
	outcome, pages = apply_page_changes(meta.get("payload") or {}, skip)
	AISession.answer_card(msg.name, "action_applied", {**meta, "results": pages})
	# the pages it changed list this chat, so opening one of them carries on here
	changed = [p["page_id"] for p in pages if p["status"] in ("created", "changed")]
	AISession(frappe.get_doc(AISession.DOCTYPE, msg.session)).add_pages(*changed)
	AISession.try_append_message(
		msg.session,
		"assistant",
		outcome,
		message_type="status",
		metadata={"card": msg.name, "pageMarks": page_marks(changed)},
	)
	created = [p for p in pages if p["status"] == "created"]
	resumed = queue_page_build(msg.session, [*(meta.get("next_builds") or []), *created])
	return {"status": "applied", "message": outcome, "pages": pages, "resumed": resumed}


def page_marks(page_ids: list[str]) -> dict[str, str]:
	"""How the card left each page, so this chat's next turn on one tells the user's
	later edits from these."""
	from builder.ai.markup import page_mark
	from builder.ai.page_writer import load_page_root

	return {page_id: page_mark(load_page_root(page_id)) for page_id in page_ids}


def resume_after_action(
	session_id: str, outcome: str, card: dict | None = None, approved: bool = True
) -> bool:
	"""Carry on with the plan once a confirm-gated action has been decided.

	A confirm card authorises a step, it does not change the plan, so ending the turn
	there left the user typing "continue" to re-trigger the job. Best effort: the
	action is already applied and must not be undone by a queue failure. `card` is the
	card's metadata; a card from before it kept any of this carries on as it always did.
	`approved` is False after a Skip.
	"""
	if AISession.is_session_running(session_id):
		return False
	card = card or {}
	job = {}
	# a card raised in a page build hands on the approved pages still to build, as its turn would have
	if card.get("next_builds"):
		job["next_builds"] = card["next_builds"]
	# skills and inherit_revert are passed only when set, so a worker still on older code never gets them.
	# A card saved before cards kept sameStep carries no skill on, as then, and nor does a Skip: the
	# skill's tools from round 1 would make the declined step one call away.
	if approved and "sameStep" in card and (skill := approved_skill(card.get("kind"))):
		job["skills"] = [skill]
	# Reverting the next reply cuts the chat back to the card turn's prompt, so its Revert should undo
	# that whole turn: the runner takes the card's snapshot while the page is as the card left it.
	if card.get("revertSnapshot") and card.get("revertMark"):
		job["inherit_revert"] = {
			"snapshot": card["revertSnapshot"],
			"mark": card["revertMark"],
			"page_id": card.get("pageId"),
		}
	# run_agent_job does not persist its prompt, so no phantom "continue" in the chat. The outcome
	# is already a status row, which history replays now, so the prompt doesn't repeat it.
	return continue_session(session_id, resume_prompt(outcome, card), page_id=card_page(card), **job)


# The longest recap of the card's turn a resumed turn reads (card_recap).
RECAP_LIMIT = 1500
SAME_STEP_LINES = {
	"ran": "{tool} ran",
	"applied": "{tool} was applied",
	"failed": "{tool} failed",
	"not_run": "{tool} did not run, call it again if you still need it",
}


def resume_prompt(outcome: str, card: dict) -> str:
	"""The resumed turn's prompt: that the card was answered, what the card's turn had done, and to
	carry on. How the card came out is its status row, which history replays, so `outcome` is left
	out. A card saved before the recap existed keeps the prompt it always had."""
	answered = "The card above was answered."
	carry_on = "Continue with what you were doing. Do not repeat this step."
	if "sameStep" not in card:
		return f"{answered} {carry_on}"
	# The one turn seen live re-checked every page after its last step had been approved.
	carry_on += " If it was your last step, say so in one sentence and stop."
	return "\n\n".join(part for part in (answered, card_recap(card), carry_on) if part)


def card_recap(card: dict) -> str:
	"""What the card's turn did before asking, from what the card kept: history replays only the
	card's text, so the resumed turn would not know. Its last narration, how the other calls of the
	step that asked came out, then the steps it took, within RECAP_LIMIT."""
	steps = card.get("steps") or []
	lines = []
	if said := [s["text"] for s in steps if s.get("kind") == "text" and s.get("text")]:
		lines.append(f"Before asking you said: {said[-1].strip()[:400]}")
	if same := [same_step_line(step) for step in card.get("sameStep") or []]:
		lines.append(f"In the step that asked: {'; '.join(same)}.")
	done = [s["summary"] for s in steps if s.get("kind") == "tool" and s.get("summary")][-12:]
	# the oldest steps go first: the newest are what led up to the card
	while done:
		recap = "\n".join([*lines, f"Steps you took this turn: {'; '.join(done)}."])
		if len(recap) <= RECAP_LIMIT:
			return recap
		done = done[1:]
	recap = "\n".join(lines)
	return recap if len(recap) <= RECAP_LIMIT else recap[: RECAP_LIMIT - 1] + "…"


def same_step_line(step: dict) -> str:
	line = SAME_STEP_LINES.get(step.get("status"), "{tool}").format(tool=step.get("tool"))
	return f"{line} ({step['result']})" if step.get("result") else line


def approved_skill(kind: str | None) -> str | None:
	"""The skill the card's tool is bound to: skills reset every turn, and without it the resumed
	turn spends a round reading it again before its next tool (seed_sample_data after
	create_doctype) is offered."""
	from builder.ai.agent.registry import build_default_registry

	tool = build_default_registry().get(kind) if kind else None
	return tool.skill if tool else None


def card_page(card: dict) -> str | None:
	"""The page the card's turn worked on, which is not the open one in a page build; None
	when the card kept none or the page has gone since."""
	page_id = card.get("pageId")
	return page_id if page_id and frappe.db.exists("Builder Page", page_id) else None


def queue_page_build(
	session_id: str, builds: list[dict], user: str | None = None, turn_ticket: str | None = None
) -> bool:
	"""Build the first of the approved new pages off-screen; its turn hands on the rest, and
	its `turn_ticket` with them."""
	if not builds:
		return False
	page = builds[0]
	prompt = (
		f"The user approved the new page “{page['title']}” ({page['route']}). It now exists and is "
		"empty. Build it now: it is your working page this turn. They already said yes, so don't ask "
		"anything first and keep its title and route; read the site pages you need to match, then "
		"build it from the brief you "
		f"proposed:\n{page.get('brief') or '(no brief, use the conversation)'}\n\n"
		"Finish with a short summary of what you built."
	)
	return continue_session(
		session_id,
		prompt,
		page_id=page["page_id"],
		turn_ticket=turn_ticket,
		next_builds=builds[1:],
		user=user,
	)


def continue_session(
	session_id: str, prompt: str, page_id: str | None = None, turn_ticket: str | None = None, **job
) -> bool:
	"""Queue a turn the server starts itself, on the session's model and effort. The
	chat stays on the session's page; `page_id` is the page that turn works on. A turn
	queued by a running one takes over its `turn_ticket`. A turn that can't be queued
	says why in the chat."""
	from builder.ai.site_key import UsageLimitError, ensure_allowance_left

	try:
		open_page, model = frappe.db.get_value(AISession.DOCTYPE, session_id, ["page", "selected_model"])
		if not open_page:
			return False
		resolved_model = ModelRegistry.get_default(model or "openrouter")
		turn = AISession.latest_turn_metadata(session_id)
		thinking = turn_effort(turn.get("effort"), resolved_model)
		# A job that can't find its key fails out of sight, so check before queueing it.
		ensure_allowance_left(resolve_api_key(resolved_model))
		if turn_ticket:
			ticket = TurnQueue.take_over(turn_ticket, thinking.job_timeout)
		elif not (ticket := TurnQueue.claim(thinking.job_timeout)):
			return refuse_turn(session_id, TurnQueue.busy_message())
		TurnQueue.enqueue(
			ticket,
			thinking.job_timeout,
			prompt=prompt,
			model=resolved_model,
			user=job.pop("user", None) or frappe.session.user,
			page_id=page_id or open_page,
			open_page_id=open_page,
			session_id=session_id,
			canvas_theme=turn.get("canvasTheme"),
			effort=thinking.level,
			**job,
		)
		return True
	except UsageLimitError as e:
		return refuse_turn(session_id, str(e))
	except Exception:
		logger.warning(f"could not continue session {session_id}", exc_info=True)
		return False


def refuse_turn(session_id: str, message: str) -> bool:
	"""End a turn that was never queued the way a failed one ends: with its reason in the chat."""
	AISession.try_append_message(
		session_id, "assistant", message, message_type="status", metadata={"status": "error"}
	)
	return False


@frappe.whitelist()
def steer(session_id: str, prompt: str = "", now: bool = False):
	"""Queue a message for the running turn; the loop reads it in at its next round,
	or with `now` drops the step it is on to read it straight away. With no turn
	running nothing would read it, so the chat sends it as a turn."""
	ensure_session_owner(session_id)
	if not (prompt.strip() or now) or not AISession.is_session_running(session_id):
		return {"status": "not_running"}
	if prompt.strip():
		AISession.queue_note(session_id, prompt.strip())
	if now:
		AISession.send_notes_now(session_id)
	return {"status": "queued"}


@frappe.whitelist()
def take_back_notes(session_id: str):
	"""The notes the running turn hasn't read yet, out of its queue, to edit or drop."""
	ensure_session_owner(session_id)
	return {"notes": AISession.pop_notes(session_id)}


@frappe.whitelist()
@has_page_write()
def cancel(session_id: str):
	"""Request that the currently-running turn for this session abort at its
	next stream chunk. The loop closes the LLM stream — Anthropic / OpenRouter
	stop billing for further tokens once the connection drops."""
	from builder.ai.agent.loop import EVENT_PREFIX
	from builder.ai.turn_state import TurnState

	if not session_id:
		return {"status": "ok"}
	ensure_session_owner(session_id)
	# A turn still waiting for a worker: its job ends as it starts, before any model call. First,
	# so a job starting meanwhile either sees the mark or is running for the flag below.
	if TurnState.cancel_queued(session_id):
		return {"status": "queued"}
	frappe.cache.set_value(f"builder_ai_cancel:{session_id}", "1", expires_in_sec=300)
	# Only a live loop acknowledges the flag. If no live job runs a turn (it crashed, was
	# killed, timed out, or never started), tell the panel directly — otherwise
	# "Cancelling…" spins forever.
	if not AISession.is_session_running(session_id):
		channel = frappe.db.get_value("Builder AI Session", session_id, "page") or session_id
		frappe.publish_realtime(
			f"{EVENT_PREFIX}_error_{channel}",
			{"session_id": session_id, "message": "That run is no longer active."},
			user=frappe.session.user,
		)
		return {"status": "not_running"}
	return {"status": "ok"}


@frappe.whitelist()
@has_page_write()
def revert_to_message(session_id: str, message_id: str):
	"""Rewind the conversation to before the given turn: delete that turn's user
	prompt, its assistant reply, and every message after it. The page itself is
	restored separately by the client via the turn's snapshot."""
	session = AISession.get(session_id)
	session.truncate_from_turn(message_id)
	return {"messages": session.get_messages()}


PROVIDER_FIELDS = (
	"provider_name",
	"route_prefix",
	"litellm_provider",
	"api_base",
	"enabled",
)


@frappe.whitelist()
def save_ai_provider(provider: dict, name: str | None = None) -> str:
	"""Create or update a provider from the settings UI. An omitted api_key keeps
	the stored one: the client never receives it (keys live in __Auth), so without
	this, editing the API base would wipe the key."""
	if not frappe.has_permission("Builder AI Provider", "write"):
		frappe.throw(_("You are not permitted to manage AI providers"), frappe.PermissionError)

	doc = (
		frappe.get_doc("Builder AI Provider", name)
		if name and frappe.db.exists("Builder AI Provider", name)
		else frappe.new_doc("Builder AI Provider")
	)
	for field in PROVIDER_FIELDS:
		if field in provider:
			doc.set(field, provider[field])
	if provider.get("api_key"):
		doc.api_key = provider["api_key"]
	doc.save()
	return doc.name


@frappe.whitelist()
def import_provider_models(provider: str) -> dict:
	"""Add every chat model a gateway advertises at /models, right now rather than
	on the picker's next sync. Existing rows are left alone, so this is safe to re-run."""
	if not frappe.has_permission("Builder AI Model", "create"):
		frappe.throw(_("You are not permitted to manage AI models"), frappe.PermissionError)

	doc = frappe.get_doc("Builder AI Provider", provider)
	if not doc.base_url():
		frappe.throw(_("This provider has no API Base to ask"))
	try:
		return GatewayListing(doc).refresh()
	except Exception as e:
		from builder.ai.site_key import redact

		logger.warning(f"import_provider_models failed for {provider}: {redact(str(e))}")
		# the site config gateway's address is the host's, so it goes by its name
		where = doc.name if doc.from_site_config else doc.base_url()
		frappe.throw(_("Could not reach {0}: {1}").format(where, redact(str(e))[:200]))


@frappe.whitelist()
def delete_ai_provider(provider: str) -> None:
	"""Delete a provider with its models. A provider refuses to go while models still
	point at it, so they go first, in the same request; the one site config owns never goes."""
	frappe.get_doc("Builder AI Provider", provider).guard_site_config_row()
	for model in frappe.get_all("Builder AI Model", filters={"provider": provider}, pluck="name"):
		frappe.delete_doc("Builder AI Model", model)
	frappe.delete_doc("Builder AI Provider", provider)


@frappe.whitelist()
def sync_ai_models(provider: str | None = None) -> None:
	"""Pick up models the providers added or retired since the last sync: one
	provider right now (its errors reach the user), or every gateway, with the
	stale discovered providers queued so opening /providers never waits on them."""
	if not frappe.has_permission("Builder AI Model", "create"):
		return
	if provider:
		sync_one_provider(frappe.get_doc("Builder AI Provider", provider))
		return
	GatewayListing.sync_all(force=True)
	Discovery.refresh_in_background()


def sync_one_provider(doc) -> None:
	from builder.ai.presets import readable_error

	discovery = Discovery(doc)
	try:
		if doc.base_url():
			GatewayListing(doc).refresh()
		elif discovery.preset:
			discovery.sync()
	except Exception as e:
		frappe.throw(readable_error(str(e))[0])


@frappe.whitelist()
def get_provider_credits(provider: str) -> dict | None:
	"""The balance a gateway reports at its credits_url, or None when it reports none."""
	if not frappe.has_permission("Builder AI Provider", "read"):
		frappe.throw(_("You are not permitted to view AI providers"), frappe.PermissionError)

	doc = frappe.get_doc("Builder AI Provider", provider)
	if doc.from_site_config:
		return get_site_ai_credits()
	return GatewayListing(doc).credits() if doc.api_base else None


@frappe.whitelist()
def get_site_ai_credits() -> dict | None:
	"""The balance of the AI credits Frappe Cloud gives this site, or None when it gives none. A host
	that meters the site key shares it between sites, so its balance is the host's own business: the
	site sees its allowance instead (get_site_ai_allowance). Anthropic reports no balance at all."""
	from builder.ai.site_key import allowance

	frappe.has_permission("Builder AI Provider", "read", throw=True)
	entry = get_site_ai_key(fresh=True)
	if not (entry and entry.credits_url) or allowance():
		return None
	return fetch_credits(entry.credits_url, {"Authorization": f"Bearer {entry.api_key}"})


@frappe.whitelist()
@has_page_write()
def get_site_ai_allowance() -> dict | None:
	"""How much of its allowance for the site config key this site has left, when a host meters it."""
	from builder.ai.site_key import allowance_status

	return allowance_status() if get_site_ai_key() else None


@frappe.whitelist()
@has_page_write()
def get_ai_models():
	# a stale list is refreshed behind the picker, which shows what is stored meanwhile
	GatewayListing.refresh_in_background()
	Discovery.refresh_in_background()
	return ModelRegistry.available()


@frappe.whitelist()
@has_page_write()
def ai_setup_state():
	"""What the connect menu needs: the providers on offer, and whether anything
	usable is already connected. Never returns a key."""
	from builder.ai import presets

	# An install that hasn't migrated has no provider table at all. Say so plainly
	# rather than raising behind a screen that then renders empty.
	if not frappe.db.exists("DocType", "Builder AI Provider"):
		return {"configured": False, "models": 0, "providers": 0, "needs_migrate": True, "presets": []}

	presets.sync_site_provider()
	providers = frappe.get_all("Builder AI Provider", filters={"enabled": 1}, pluck="name")
	settings_key = settings_api_key()
	# A provider carrying its own key is enough on its own — a self-hosted gateway
	# never needs the shared OpenRouter one.
	has_key = bool(settings_key) or any(
		frappe.get_cached_doc("Builder AI Provider", name).resolved_key() for name in providers
	)
	return {
		"configured": has_key and bool(frappe.db.count("Builder AI Model", {"enabled": 1})),
		"models": frappe.db.count("Builder AI Model", {"enabled": 1}),
		"providers": len(providers),
		"presets": [presets.public_preset(p) for p in presets.PRESETS],
	}


@frappe.whitelist()
@has_page_write()
def connect_ai_provider(preset: str, api_key: str = ""):
	"""Connect a provider by its key: checked, saved, and its frontier models found.
	Returns the provider and the models now on offer, best first."""
	from builder.ai import presets

	found = presets.find_preset(preset)
	if not found or found.get("custom") or found.get("oauth"):
		frappe.throw(_("{0} doesn't connect with a key").format(preset))
	return presets.connect(found, api_key)


@frappe.whitelist()
@has_page_write()
def get_addable_models(provider: str):
	"""Everything a provider serves that Bob could use and isn't offering, newest
	first: the way to a model the frontier leaves out, like an open-weights one."""
	from builder.ai.catalog import ProviderCatalog
	from builder.ai.presets import readable_error

	try:
		models = ProviderCatalog(frappe.get_doc("Builder AI Provider", provider)).offered()
	except Exception as e:
		frappe.throw(readable_error(str(e))[0])
	return [
		{
			"model_id": m["id"],
			"label": m["label"],
			"released": m.get("released"),
			"context": m.get("context"),
			# unknown for a gateway's models, which nothing describes
			"vision": "image" in m["input"] if m.get("input") else None,
		}
		for m in models
	]


@frappe.whitelist()
@has_page_write()
def add_ai_model(provider: str, model_id: str):
	"""Switch a model on by hand. Discovery never switches it off again."""
	from builder.ai.catalog import ProviderCatalog

	return ProviderCatalog(frappe.get_doc("Builder AI Provider", provider)).add(model_id)


@frappe.whitelist()
@has_page_write()
def start_codex_login():
	"""Begin a ChatGPT sign-in: the code to show, the page to enter it on, and the state to poll."""
	refuse_codex_when_isolated()
	from builder.ai import codex_login
	from builder.ai.codex import CodexError

	try:
		return codex_login.start()
	except CodexError as e:
		return {"status": "failed", "message": str(e)}


@frappe.whitelist()
@has_page_write()
def poll_codex_login(state: str):
	"""Where a ChatGPT sign-in stands: pending, approved, connected (with its models), failed or expired."""
	refuse_codex_when_isolated()
	from builder.ai import codex_login
	from builder.ai.codex import CodexError

	try:
		return codex_login.poll(state)
	except CodexError as e:
		return {"status": "failed", "message": str(e)}


@frappe.whitelist()
@has_page_write()
def start_codex_browser_login():
	"""The fallback sign-in, for a workspace without device codes: a link to open,
	whose localhost redirect the user pastes into finish_codex_login."""
	refuse_codex_when_isolated()
	from builder.ai import codex_login

	return codex_login.start_browser()


@frappe.whitelist()
@has_page_write()
def finish_codex_login(redirect_url: str):
	"""Complete a browser-link sign-in from the pasted redirect URL."""
	refuse_codex_when_isolated()
	from builder.ai import codex_login
	from builder.ai.codex import CodexError

	try:
		return codex_login.finish(redirect_url)
	except CodexError as e:
		return {"status": "failed", "message": str(e)}


@frappe.whitelist()
@has_page_write()
def get_ai_session(page_id: str, model: str | None = None, session_id: str | None = None):
	"""One page can hold several parallel chat sessions. With `session_id` this loads
	that specific session; without it, the page's most recently used one. Reading
	never creates a session: a page nobody has chatted on gets a blank one, and
	`run` creates the session with the chat's first message."""
	if not page_id or page_id == "new" or not frappe.db.exists("Builder Page", page_id):
		return blank_session(page_id, model)

	if not (session_id and AISession.can_open(session_id, page_id)):
		session_id = AISession.last_used(AISession.on_page(page_id))
	if not session_id:
		return blank_session(page_id, model)
	from builder.ai.turn_state import TurnState

	session = AISession.get(session_id, page_id=page_id)
	turn = TurnState.turn(session.name)
	return {
		"session_id": session.name,
		"page_id": session.page,
		"selected_model": session.selected_model,
		"last_task_type": session.last_task_type,
		"messages": session.get_messages(),
		"is_running": turn["state"] == "running",
		# a queued or running turn, with its steps so far: a chat opened mid-turn shows them
		"turn": turn if turn["state"] != "idle" else None,
	}


def blank_session(page_id: str, model: str | None) -> dict:
	return {
		"session_id": "",
		"page_id": page_id,
		"selected_model": model or "",
		"last_task_type": None,
		"messages": [],
		"is_running": False,
		"turn": None,
	}


@frappe.whitelist()
@has_page_write()
def turn_status(session_id: str, reason: str | None = None):
	"""Where a chat's turn is, for a chat that may have missed its events (its socket reconnected,
	its tab came back, a turn went quiet): {state: queued | running | idle, steps}. Reads the cache
	only. The chat's own user only, a System Manager included: the steps hold the model's reasoning."""
	from builder.ai.turn_state import TurnState

	if frappe.db.get_value(AISession.DOCTYPE, session_id, "session_user") != frappe.session.user:
		frappe.throw(_("You do not have access to this AI session"), frappe.PermissionError)
	return TurnState.checked(session_id, reason)


@frappe.whitelist()
@has_page_write()
def list_page_ai_sessions(page_id: str, limit: int = 20):
	"""This page's chat sessions for the current user — powers the session switcher."""
	if not page_id or page_id == "new":
		return []
	rows = frappe.get_all(
		AISession.DOCTYPE,
		filters={**AISession.on_page(page_id), "status": "Active"},
		fields=["name", "title", "last_interaction_on"],
		order_by="last_interaction_on desc",
		limit=min(int(limit), 50),
	)
	# A user-set title wins; otherwise the first user message names the session.
	for r in rows:
		r["title"] = r["title"] or frappe.db.get_value(
			AISession.MESSAGE_DOCTYPE,
			{"session": r["name"], "role": "user"},
			"content",
			order_by="creation asc",
		)
	return rows


@frappe.whitelist()
@has_page_write()
def delete_ai_session(session_id: str):
	ensure_session_owner(session_id)
	# The session's on_trash takes its messages with it.
	frappe.delete_doc(AISession.DOCTYPE, session_id, ignore_permissions=True)
	return {"status": "ok"}


@frappe.whitelist()
@has_page_write()
def update_session_message_metadata(session_id: str, metadata: dict):
	"""Persist client-side metadata (affectedBlocks, affectedScripts) onto the last
	assistant message so it survives page reloads."""
	if not session_id or not frappe.db.exists(AISession.DOCTYPE, session_id):
		return
	session = AISession.get(session_id)  # asserts ownership
	safe_meta = {k: metadata[k] for k in ("affectedBlocks", "affectedScripts") if k in metadata}
	session.update_last_assistant_metadata(safe_meta)


@frappe.whitelist()
@has_page_write()
def test_api_key(provider: str | None = None, api_key: str | None = None):
	"""Call the cheapest model this key can reach and report what happened. With a
	provider, tests THAT provider's key and one of its models (or `api_key`, a key
	typed into its form but not saved yet); without, the OpenRouter key in Builder
	Settings."""
	typed_key = api_key if provider else None
	if provider:
		model = frappe.db.get_value("Builder AI Model", {"provider": provider, "enabled": 1}, "name")
		if not model:
			return {"success": False, "message": _("Add a model to this provider first")}
		actual_model = model
		api_key = typed_key or resolve_api_key(model)
	else:
		api_key = settings_api_key()
		if not api_key:
			return {"success": False, "message": _("Please set an OpenRouter API key")}
		actual_model = ModelRegistry.get_default("openrouter")

	import litellm

	from builder.ai.llm import call_metered, prepare_request, route
	from builder.ai.site_key import Charge, UsageLimitError, redact, redacted_traceback

	# route() prefers the provider's stored key, and the typed one is what's under test
	call_model, overrides, routed_key = route(actual_model, api_key)
	key = typed_key or routed_key
	messages = [{"role": "user", "content": "Say 'OK' if you can read this"}]
	params = prepare_request(call_model, messages, {"max_tokens": 10})
	try:
		call_metered(
			Charge.open(key, messages, params, model=call_model),
			False,
			litellm.completion,
			model=call_model,
			**overrides,
			messages=messages,
			api_key=key,
			drop_params=True,
			**params,
		)
		return {"success": True, "message": _("API key is valid")}
	except UsageLimitError as e:
		return {"success": False, "message": str(e)}
	except Exception as e:
		logger.error(f"test_api_key failed: {redacted_traceback()}")
		return {"success": False, "message": redact(str(e))}


@frappe.whitelist()
@has_page_write()
def get_active_build(page_id: str):
	"""The in-flight generation stream for this page, so an editor that loads (or
	refreshes) mid-build replays the live preview instead of the stale draft."""
	from builder.ai.agent.artifact import stream_buffer_key

	raw = frappe.cache().get_value(stream_buffer_key(page_id))
	return frappe.parse_json(raw) if raw else None


def refuse_codex_when_isolated():
	"""frappe.page gives its sites operator-managed AI; a ChatGPT plan login must not be stored on a shared
	host, whether a tenant's (mounted) or the host's own (isolated by the builder_is_isolated hook)."""
	from builder.utils import is_isolated

	if is_isolated():
		frappe.throw(_("ChatGPT sign-in is not available on this site."), frappe.PermissionError)
