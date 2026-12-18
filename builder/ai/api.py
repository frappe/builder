"""Whitelisted endpoints for Builder AI.

A single conversational entry point — `run` — drives the unified agent loop for
everything (generation, editing, scripts, clarification). The remaining
endpoints are flow-agnostic session/model helpers.
"""

import logging
import math

import frappe
from frappe import _
from frappe.utils import sbool
from frappe.utils.telemetry import capture

from builder.ai import auto_publish
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.page_changes import page_row
from builder.ai.agent.workspace import get_workspace_class
from builder.ai.attachments import TurnImages
from builder.ai.discovery import Discovery
from builder.ai.documents import TurnDocuments
from builder.ai.host_policy import check_prompt
from builder.ai.llm import Effort, resolve_api_key, route, settings_api_key
from builder.ai.models import GatewayListing, ModelRegistry, fetch_credits
from builder.ai.presets import get_site_ai_key
from builder.ai.screen import save_screen
from builder.ai.session import AISession, page_home, page_of
from builder.ai.turns import TurnQueue
from builder.utils import has_page_write

logger = frappe.logger("builder.ai.api")
logger.setLevel(logging.INFO)


@frappe.whitelist()
@has_page_write()
def run(
	prompt: str,
	home: str,
	model: str | None = None,
	session_id: str | None = None,
	images: list | None = None,
	display_text: str | None = None,
	effort: str | None = None,
	screen_context: dict | None = None,
	documents: list | None = None,
	attached_blocks: list | None = None,
):
	"""Single entry point: run the agent for one user turn of the chat at `home`, such as
	"page:<id>" in the editor, "dashboard" or a plugin's home. `screen_context` is what the user's
	screen shows (builder.ai.screen), in the keys the home's workspace takes. `attached_blocks` are the blocks of the
	open page the user attached to this message, which it is about.

	The server edits the page authoritatively from draft_blocks and mirrors the
	accepted ops to the canvas.
	"""
	logger.info(f"run: home={home}, model={model}, session_id={session_id}")
	get_workspace_class(home)
	save_screen(home, screen_context or {})
	page_id = page_of(home)

	attached = TurnImages.from_request(images)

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
	# before the ticket and before anything is saved: a refused message leaves no trace in the chat
	check_prompt(prompt)
	ticket = queue_ticket(resolved_model, thinking, images=len(attached), text=docs.chars())

	# Attached files are one-turn data URIs: saved as site files they gain real URLs
	# that later turns can replay and a generation brief can carry as REFERENCE IMAGE.
	attached.save()
	docs.save()

	if not session_id:
		session_id = AISession.create({"home": home}, model).name

	if session_id:
		session = AISession.get(session_id)
		session.move_to(home)
		# each message keeps the page it was sent from, since a chat goes on across pages
		msg_meta: dict = {}
		if page_id:
			msg_meta["page"] = page_row(page_id)
		if screen_context:
			msg_meta["screen_context"] = screen_context
		# the chat tells a message by it from one sent while these blocks were in the screen context
		msg_meta["attached_blocks"] = attached_blocks or []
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
		home=home,
		screen_context=screen_context,
		# only the editor attaches blocks, and only a page's workspace takes them
		**({"workspace_args": {"attached_blocks": attached_blocks}} if attached_blocks else {}),
		session_id=session_id,
		images=attached.payload(),
		effort=thinking.level,
		# only when there are any: a worker still on the code before documents takes no such argument
		**({"documents": docs.payload()} if docs else {}),
	)
	capture("builder_ai_used", "builder")
	frappe.local.response.http_status_code = 202
	response = {"status": "accepted", "session_id": session_id}
	if fonts := docs.fonts():
		response["fonts"] = fonts
	return response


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

	msg = frappe.get_doc(AISession.MESSAGE_DOCTYPE, message_id)
	owner = frappe.db.get_value(AISession.DOCTYPE, msg.session, "session_user")
	if owner != frappe.session.user:
		frappe.throw(_("This action does not belong to you"), frappe.PermissionError)
	if msg.status != "pending_action":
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
			resumed = resume_after_action(msg.session, outcome)
		return {"status": "skipped", "resumed": resumed}

	if on_pages:
		return confirm_page_changes(msg, meta, skip)
	result = apply_pending_action(meta.get("kind"), meta.get("payload") or {})
	frappe.db.set_value(AISession.MESSAGE_DOCTYPE, message_id, "status", "action_applied")
	# The OUTCOME becomes part of the conversation — visible in the chat after a
	# reload, and context for the agent's next turn (it knows what was applied).
	AISession.try_append_message(msg.session, "assistant", result, message_type="status")
	resumed = resume_after_action(msg.session, result)
	return {"status": "applied", "message": result, "resumed": resumed}


def confirm_page_changes(msg, meta: dict, skip: list | None = None) -> dict:
	"""Apply a page card. Each page's result lands on the card itself, and new pages are
	built next, one turn each, with the chat staying on the page it belongs to."""
	from builder.ai.agent.page_changes import apply_page_changes

	if AISession.is_session_running(msg.session):
		frappe.throw(_("Bob is still working. Apply this once the current reply is done."))
	outcome, pages = apply_page_changes(meta.get("payload") or {}, skip)
	AISession.answer_card(msg.name, "action_applied", {**meta, "results": pages})
	changed = [p["page_id"] for p in pages if p["status"] in ("created", "changed")]
	# how the card left each page, so the next turn there tells the user's later edits from these
	AISession.try_append_message(
		msg.session,
		"assistant",
		outcome,
		message_type="status",
		metadata={
			"card": msg.name,
			"pageMarks": {page_id: PageWorkspace(page_home(page_id)).saved_mark for page_id in changed},
		},
	)
	created = [p for p in pages if p["status"] == "created"]
	resumed = queue_page_build(msg.session, [*(meta.get("next_builds") or []), *created])
	return {"status": "applied", "message": outcome, "pages": pages, "resumed": resumed}


def resume_after_action(session_id: str, outcome: str) -> bool:
	"""Carry on with the plan once a confirm-gated action has been decided.

	A confirm card authorises a step, it does not change the plan, so ending the turn
	there left the user typing "continue" to re-trigger the job. Best effort: the
	action is already applied and must not be undone by a queue failure.
	"""
	if AISession.is_session_running(session_id):
		return False
	# run_agent_job does not persist its prompt, so no phantom "continue" in the chat
	return continue_session(
		session_id, f"{outcome}\n\nContinue with what you were doing. Do not repeat this step."
	)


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
	work = {"page_id": page["page_id"], "next_builds": builds[1:]}
	return continue_session(session_id, prompt, workspace_args=work, turn_ticket=turn_ticket, user=user)


def continue_session(
	session_id: str,
	prompt: str,
	workspace_args: dict | None = None,
	turn_ticket: str | None = None,
	**job,
) -> bool:
	"""Queue a turn the server starts itself, on the session's model and effort. The
	chat stays at its home. `workspace_args` go to the home's workspace, such as the page
	a build turn builds. A turn queued by a running one takes over its `turn_ticket`. A turn
	that can't be queued says why in the chat."""
	from builder.ai.site_key import UsageLimitError, ensure_allowance_left

	try:
		home, model = frappe.db.get_value(AISession.DOCTYPE, session_id, ["home", "selected_model"])
		resolved_model = ModelRegistry.get_default(model or "openrouter")
		turn = AISession.latest_turn_metadata(session_id)
		thinking = turn_effort(turn.get("effort"), resolved_model)
		if attached := turn.get("attached_blocks"):
			workspace_args = {"attached_blocks": attached, **(workspace_args or {})}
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
			home=home,
			screen_context=turn.get("screen_context"),
			workspace_args=workspace_args,
			session_id=session_id,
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
		check_prompt(prompt)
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
	from builder.ai import locks
	from builder.ai.agent.events import EVENT_PREFIX

	if not session_id:
		return {"status": "ok"}
	ensure_session_owner(session_id)
	frappe.cache.set_value(f"builder_ai_cancel:{session_id}", "1", expires_in_sec=300)
	# Only a live loop acknowledges the flag. If no turn holds the session lock
	# (the run crashed, timed out, or never started), tell the panel directly —
	# otherwise "Cancelling…" spins forever.
	if not locks.held(locks.session_key(session_id)):
		channel = frappe.db.get_value(AISession.DOCTYPE, session_id, "home")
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
		"auto_publish": auto_publish.is_on(),
	}


@frappe.whitelist(methods=["POST"])
@has_page_write()
def set_auto_publish(on: bool):
	"""Whether this user's finished Bob edits go live without a Publish click."""
	auto_publish.set_on(sbool(on))
	return {"auto_publish": auto_publish.is_on()}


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
def get_ai_session(home: str, model: str | None = None, session_id: str | None = None):
	"""With `session_id` this loads that chat, from any home: chats are global. Without
	it, the most recently used chat that lives at the home. Reading never creates a
	session: a home with no chat gets a blank one, and `run` creates the session with the
	chat's first message."""
	page_id = page_of(home)
	if page_id and not frappe.db.exists("Builder Page", page_id):
		return blank_session(home, model)

	if not (session_id and AISession.can_open(session_id)):
		session_id = AISession.last_used({"home": home, "session_user": frappe.session.user})
	if not session_id:
		return blank_session(home, model)
	session = AISession.get(session_id)
	is_running = AISession.is_session_running(session.name)
	return {
		"session_id": session.name,
		"home": session.home,
		"selected_model": session.selected_model,
		"last_task_type": session.last_task_type,
		"messages": session.get_messages(),
		"is_running": is_running,
		# the running turn's steps and text so far, for a chat that reloads mid-turn
		"live_turn": AISession.live_turn(session.name) if is_running else {},
	}


def blank_session(home: str, model: str | None) -> dict:
	return {
		"session_id": "",
		"home": home,
		"selected_model": model or "",
		"last_task_type": None,
		"messages": [],
		"is_running": False,
		"live_turn": {},
	}


@frappe.whitelist()
@has_page_write()
def list_ai_sessions(limit: int = 20):
	"""The current user's chats, from every home. Powers the session switcher."""
	rows = frappe.get_all(
		AISession.DOCTYPE,
		filters={"session_user": frappe.session.user, "status": "Active"},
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
	# the Responses API, which OpenAI's own models go through, refuses fewer than 16
	params = prepare_request(call_model, messages, {"max_tokens": 16})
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
