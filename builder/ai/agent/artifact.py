"""Artifact generators — produce a large streamed artifact for a tool.

An *artifact tool* (one that sets `artifact=` on its `Tool`) delegates its
execution to a generator here. The generator runs on the user's selected *heavy*
model and streams the artifact to the client as plain content — reliable, unlike
tool-call argument streaming, which providers buffer (the canvas would stay
blank for the whole completion). After streaming, it returns the canonical
client op(s) for the loop to emit so the frontend applies the authoritative,
fully-parsed result.

The agent calling the tool is the only trigger: when the fast conversational
model decides to build the page, it calls `generate_page(brief=…)` and the loop
hands off here. No DB status or out-of-band heuristic gates generation.
"""

import base64
import logging
import re
import time
from typing import TYPE_CHECKING

import frappe

from builder.ai import llm
from builder.ai.agent.selectors import block_label
from builder.ai.block_codec import BlockCodec
from builder.public_fetch import public_session

if TYPE_CHECKING:
	from builder.ai.agent.page_request import ForkedRequest
	from builder.ai.agent.registry import ToolContext

logger = frappe.logger("builder.ai.agent.artifact")
logger.setLevel(logging.INFO)

# Brief marker lines the design flow emits for images the generator should SEE
# (not just place): the user's reference and the chosen hero shot.
IMAGE_MARKER_RE = re.compile(r"(?:REFERENCE|HERO) IMAGE:\s*(\S+)", re.IGNORECASE)
MAX_ATTACHED_IMAGES = 2
# As large as an image a chat message may carry: a turn's job reads its own images back from their files.
MAX_IMAGE_BYTES = BlockCodec.MAX_IMAGE_DATA_URL * 3 // 4
IMAGE_CHECK_TIMEOUT = 5
# A run a hosting app keeps off the web has neither (frappe.page's control site): it then requests no outside
# address for a brief's image, and hands none to the provider to fetch either.
WEB_TOOLS = frozenset({"read_url", "search_images"})


def image_url_resolves(url: str) -> bool:
	"""Whether the provider will be able to fetch this image.

	An attached URL is downloaded by the provider, and one it cannot reach fails
	the ENTIRE completion (OpenRouter: 400 "Error while downloading file. Upstream
	status code: 404"), which the user sees as "Something went wrong". Models
	retype these URLs out of search results and transpose digits, so a cheap HEAD
	is worth it before betting the turn on one.

	The URL comes out of a brief the model wrote, so it gets the same SSRF guard
	as any other fetch, and redirects are left for the provider to follow — a
	public URL that hops to an internal address must not be probed from here.
	A 3xx still counts as resolvable, since the provider will follow it.
	"""
	try:
		session = public_session()
		r = session.head(url, timeout=IMAGE_CHECK_TIMEOUT, allow_redirects=False)
		if r.status_code in (403, 405):  # some CDNs only answer GET
			r = session.get(url, timeout=IMAGE_CHECK_TIMEOUT, stream=True, allow_redirects=False)
			r.close()
		return r.ok
	except Exception as e:
		logger.warning(f"brief image {url} unreachable: {e}")
		return False


def brief_image_parts(brief: str, skip: set[str] | None = None, web: bool = True) -> list[dict]:
	"""Resolve the brief's image markers into message image parts. https URLs are
	attached directly (the provider fetches them), unless the run is kept off the web (`web` False);
	site file paths (public or private) are read from the site and inlined as data URLs. The marker lines
	always stay in the brief text, so the model still knows the exact URLs to place in blocks."""
	parts = []
	for url in IMAGE_MARKER_RE.findall(brief or ""):
		if len(parts) >= MAX_ATTACHED_IMAGES:
			break
		if url in (skip or ()):  # already attached as the turn's own image
			continue
		if url.startswith("https://"):
			if not web:
				continue
			if not image_url_resolves(url):
				logger.warning(f"skipping unreachable brief image: {url}")
				continue
			parts.append({"type": "image_url", "image_url": {"url": url}})
		elif url.startswith(("/files/", "/private/files/")):
			data_url = read_site_image(url)
			if data_url:
				parts.append({"type": "image_url", "image_url": {"url": data_url}})
	return parts


def may_reach_web(ctx) -> bool:
	"""Whether this run may request outside addresses: not once a hosting app withheld a web tool. A turn
	(ToolContext or AgentRunner) has `tools`; a caller without them, such as a test's stub, may."""
	tools = getattr(ctx, "tools", None)
	return tools is None or not (WEB_TOOLS & tools.withheld)


def read_site_image(file_url: str) -> str | None:
	try:
		file = readable_file(file_url)
		if not file:
			return None
		content = file.get_content()
		if isinstance(content, str):
			content = content.encode()
		if not content or len(content) > MAX_IMAGE_BYTES:
			return None
		ext = (file_url.rsplit(".", 1)[-1] or "png").lower()
		mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp", "gif": "gif"}.get(ext)
		if not mime:
			return None
		return f"data:image/{mime};base64,{base64.b64encode(content).decode()}"
	except Exception as e:
		logger.warning(f"read_site_image failed for {file_url}: {e}")
		return None


def readable_file(file_url: str):
	"""A File at `file_url` the user this run acts for may read. The path may come out of a model-written
	brief, so a private file is only inlined when they may. Files with the same content share one address,
	so a user's own image can sit at an address an earlier upload of someone else's took first."""
	names = frappe.get_all(
		"File", filters={"file_url": file_url}, pluck="name", order_by="creation", limit=20
	)
	for name in names:
		file = frappe.get_doc("File", name)
		if not file.is_private or file.has_permission("read"):
			return file
	if names:
		logger.warning(f"read_site_image: {file_url} is private and not readable here")
	return None


def found_photo_list(ctx: "ToolContext") -> str:
	"""The turn's search_images results, as an inventory the generator can draw on.

	Every url here came back from a provider, so it resolves — unlike one the model
	retyped from memory. Copy them EXACTLY."""
	found = [p for p in getattr(ctx.workspace, "found_images", None) or [] if p.get("kind") != "video"]
	if not found:
		return ""
	preamble = (
		"PHOTOS AVAILABLE for this page — real results already searched for you. Use these "
		"EXACT urls in img src (copy character for character, never retype or guess one), and "
		"give every section that wants a photo one of them rather than falling back to a CSS "
		"composition. Unused ones are fine to ignore."
	)
	lines = [preamble]
	for i, p in enumerate(found, 1):
		desc = (p.get("description") or "").strip()[:100] or p.get("query") or "photo"
		lines.append(f"{i}. [{p.get('query')}] {desc} — {p.get('size')}\n   {p.get('url')}")
	return "\n".join(lines)


def found_video_list(ctx: "ToolContext") -> str:
	"""The turn's search_videos results: the footage the page may loop."""
	found = [v for v in getattr(ctx.workspace, "found_images", None) or [] if v.get("kind") == "video"]
	if not found:
		return ""
	preamble = (
		"VIDEOS AVAILABLE for this page: real footage already searched for you. Copy src and "
		"poster exactly. Loop one of them where the brand's world moves, the hero or one "
		"full-bleed band, as `video [src=<src> poster=<poster> autoplay muted loop playsinline]` "
		"filling a positioned wrapper (see the video loop technique)."
	)
	lines = [preamble]
	for i, v in enumerate(found, 1):
		lines.append(
			f"{i}. [{v.get('query')}] {v.get('description')}, {v.get('seconds')}s, {v.get('size')}\n"
			f"   src: {v.get('url')}\n   poster: {v.get('poster')}"
		)
	return "\n".join(lines)


def reference_geometry(ctx: "ToolContext") -> str:
	"""Geometry of every reference read this turn — the generator sees only the
	brief, and prose loses exactly these load-bearing values. The FIRST read is
	the page the agent was told to match (the user-named page or the home page),
	so it is labelled primary; unordered references let a stray sibling read
	restyle the build with the wrong design system."""
	reads = getattr(ctx.workspace, "reference_reads", None) or []
	if not reads:
		return ""
	preamble = (
		"REFERENCE PAGE GEOMETRY — pages of this site read this turn as references. When "
		"the brief asks this page to match them or sit in the same site, what follows is "
		"ground truth over any prose: reproduce the SAME root geometry (e.g. a shell row "
		"of rail component + scrolling main column) instead of defaulting to a plain "
		"vertical stack, and give each font the ROLE its usage shows — the dominant family "
		"is the working face for headings AND body; a font used once is a one-spot accent "
		"to reproduce in that one place (its element, its size), never the display face "
		"for every heading and never every section's opener — at most the hero moment. "
		"The reference's measured sizes beat this prompt's scale defaults: a calm "
		"reference stays calm."
	)
	if len(reads) == 1:
		return preamble + "\n\n" + reads[0]
	labelled = [
		f"PRIMARY REFERENCE — the page to match; where references disagree, THIS one is law:\n{reads[0]}"
	]
	labelled += [
		f"SECONDARY REFERENCE — background only, never the system to match:\n{read}" for read in reads[1:]
	]
	return preamble + "\n\n" + "\n\n".join(labelled)


def log_generation_quality(model: str, finish_reason: str | None, text: str, root: dict | None) -> None:
	"""Make the generation path debuggable: model, finish_reason, markup size and the
	top-level section count of what landed. A thin or broken page shows up here as a
	'length' finish or very few sections, telling a weak model from a pipeline bug."""
	sections = len(root.get("children") or []) if root else 0
	level = logging.WARNING if (finish_reason == "length" or sections <= 1) else logging.INFO
	logger.log(
		level,
		"generate_page quality | model=%s finish_reason=%s chars=%d top_sections=%s",
		model,
		finish_reason,
		len(text),
		sections,
	)
	if not root:
		logger.warning("generate_page unparsed head:\n%s", text[:800])


def stream_buffer_key(page_id: str) -> str:
	return f"builder_ai_page_stream:{page_id}"


def save_stream_buffer(ctx: "ToolContext", blocks: list) -> None:
	"""Keep the latest preview frame in Redis so an editor that loads (or refreshes)
	mid-build shows the live build instead of a stale draft."""
	frappe.cache().set_value(
		stream_buffer_key(ctx.workspace.page_id),
		frappe.as_json({"blocks": blocks, "session_id": ctx.session_id}),
		expires_in_sec=600,
	)


def clear_stream_buffer(page_id: str | None) -> None:
	if page_id:
		frappe.cache().delete_value(stream_buffer_key(page_id))


PREVIEW_INTERVAL = 0.5


class PagePreview:
	"""The live canvas preview of a page still being written: the complete lines so
	far, expanded here (the one parser) and streamed as a block tree, at most every
	PREVIEW_INTERVAL seconds."""

	def __init__(self, ctx: "ToolContext", step: dict):
		self.ctx = ctx
		# The generate_page step, which names the section being written off screen.
		self.step = step
		self.sent_at = 0.0
		self.sent_upto = 0

	def update(self, text: str) -> None:
		cut = text.rfind("\n")
		if cut <= self.sent_upto or time.monotonic() - self.sent_at < PREVIEW_INTERVAL:
			return
		from builder.ai.page_writer import expand_page_markup

		blocks, _ = expand_page_markup(text[:cut], errors=[])
		if not blocks:
			return
		self.sent_at, self.sent_upto = time.monotonic(), cut
		self.ctx.workspace.emit_to_canvas(self.ctx, "stream", kind="page_blocks", blocks=blocks)
		self.show_build_progress(blocks)
		save_stream_buffer(self.ctx, blocks)

	def show_build_progress(self, blocks: list) -> None:
		"""Off screen there is no canvas to watch the page grow on, so the build step
		names the section being written."""
		if not self.ctx.workspace.off_screen:
			return
		sections = [s for s in blocks[0].get("children") or [] if isinstance(s, dict)]
		if sections:
			self.step["summary"] = f"Section {len(sections)}: {block_label(sections[-1])}"
			self.ctx.events.publish_step(self.step)


def generate_page_markup(ctx: "ToolContext", args: dict, step: dict) -> list[dict]:
	"""Stream a complete page of markup on the heavy model, persist it to the page
	(the server is authoritative), and return a `generate_page` client op carrying
	the expanded block tree — the canvas applies that, so both sides share block ids.

	`ctx` is the turn's ToolContext. `args["brief"]` is the concise spec the
	conversational model assembled from the approved plan / conversation.
	Streams `kind="page_blocks"` frames to the canvas as the model writes
	(live preview only; the returned op is the final word).
	Returns [] if the model produced nothing usable.
	"""
	brief = (args.get("brief") or "").strip()
	title = (
		frappe.db.get_value("Builder Page", ctx.workspace.page_id, "page_title")
		if ctx.workspace.off_screen
		else None
	)
	ctx.events.emit("progress", message=f"Building {title}…" if title else "Building the page…")

	text, finish_reason = write_page(ctx, brief, step)

	if finish_reason == llm.REFUSED:
		# a page the model declined part way is not one to keep: the turn ends, saying why
		logger.info("generate_page: the model refused (model=%s, page=%s)", ctx.model, ctx.workspace.page_id)
		raise llm.Refused

	if not text.strip() or not ctx.workspace.page_id:
		logger.warning(
			"generate_page: nothing to persist (model=%s, page=%s)", ctx.model, ctx.workspace.page_id
		)
		return []

	from builder.ai import page_writer

	# The stream kept the job's transaction, and its REPEATABLE READ snapshot, open for
	# minutes, and on Postgres a page another request changed meanwhile can't be saved on
	# it (a serialization error). Commit, which keeps the round's work so far, for a fresh one.
	ctx.checkpoint()
	errors: list[str] = []
	root, data_script = page_writer.persist_page(ctx.workspace.page_id, text, errors)
	ctx.workspace.generation_errors = errors
	log_generation_quality(ctx.model, finish_reason, text, root)
	# The raw output, for diagnosing a page that came out thin or missing pieces.
	dump = frappe.get_site_path("private", "files", f"ai-generation-{ctx.workspace.page_id}.txt")
	try:
		with open(dump, "w") as f:  # nosemgrep
			f.write(text)
	except OSError:
		dump = "<unwritable>"
	if errors:
		logger.warning("generate_page: %d line(s) dropped, first: %s (raw: %s)", len(errors), errors[0], dump)
	if root is None:
		logger.warning(
			"generate_page: markup produced no blocks (model=%s), raw saved to %s", ctx.model, dump
		)
		return []
	return [{"tool_name": "generate_page", "args": {"blocks": [root], "data_script": data_script}}]


def write_page(ctx: "ToolContext", brief: str, step: dict) -> tuple[str, str | None]:
	"""Stream the page's markup and return it with the reason the model stopped. On Anthropic's API the
	agent writes it itself, carrying on from its own round (page_request.forked_request); elsewhere, or
	when that gives no page, a writer of its own does, on the generation tier."""
	# imported here, as what the writer is given is put together from this module's helpers
	from builder.ai.agent.page_request import forked_request, fresh_messages

	if (fork := forked_request(ctx, brief)) and (written := agent_writes(ctx, fork, step)):
		return written
	messages = fresh_messages(ctx, brief)
	text, finish_reason, _ = stream_markup(
		ctx,
		step,
		lambda: llm.complete(
			ctx.model,  # heavy model — generation quality
			messages,
			ctx.effort.params("complex"),
			stream=True,
			api_key=ctx.api_key,
			timeout=ctx.effort.stall_timeout,
		),
	)
	return text, finish_reason


def agent_writes(ctx: "ToolContext", fork: "ForkedRequest", step: dict) -> tuple[str, str | None] | None:
	"""The page as the agent writes it in its own conversation, or None where it wrote none: it called a
	tool instead, or the API turned the request down (a 400), which a writer of its own would not get."""
	try:
		text, finish_reason, stopped = stream_markup(
			ctx,
			step,
			lambda: llm.complete_with_tools(
				ctx.model,
				fork.messages,
				fork.tools,
				fork.params,
				stream=True,
				api_key=ctx.api_key,
				timeout=ctx.effort.stall_timeout,
			),
		)
	except Exception as exc:
		if getattr(exc, "status_code", None) != 400:
			raise
		logger.warning("generate_page: the API turned down the agent's own request, asking anew: %s", exc)
		return None
	if (text.strip() and finish_reason != "tool_calls") or stopped or finish_reason == llm.REFUSED:
		return text, finish_reason
	logger.warning("generate_page: the agent wrote no page (finish_reason=%s), asking anew", finish_reason)
	return None


def stream_markup(ctx: "ToolContext", step: dict, start) -> tuple[str, str | None, bool]:
	"""Stream the call `start` makes onto the canvas as the page grows. Returns the text, the reason the
	model stopped and whether the user stopped it."""
	text = ""
	finish_reason = None
	stopped = False
	preview = PagePreview(ctx, step)
	# Claude plans the whole page before it writes a line of it, a minute or more in which only its thinking
	# summary streams and the canvas has nothing to show. That goes into a thinking step, as in a round of the
	# loop, ending when the page starts; a model that shows no thinking leaves the step empty, off the message.
	thinking = ctx.events.add_step("thinking", status="running")
	thinking_since: float | None = time.monotonic()
	try:
		stream = start()
		for chunk in stream:
			if ctx.stop_requested():
				# Stop, but KEEP: what already streamed is paid-for, visible work.
				# Fall through to persist the partial page; a cancel ends the turn right
				# after this step returns, and notes sent now are read before the next round.
				try:
					stream.close()
				except Exception:
					pass
				logger.info("generate_page: stopped mid-stream, keeping the partial page")
				stopped = True
				break
			ctx.record_usage(chunk, model=ctx.model)  # generation streams on the heavy model
			if not chunk.choices:
				continue
			if fr := chunk.choices[0].finish_reason:
				finish_reason = fr
			delta = chunk.choices[0].delta
			if reasoning := getattr(delta, "reasoning_content", None):
				thinking["text"] = (thinking.get("text") or "") + reasoning
				ctx.events.emit("stream", chunk=reasoning, kind="reasoning")
			if content := getattr(delta, "content", None):
				if thinking_since is not None:
					ctx.events.finish_step(thinking, started=thinking_since)
					thinking_since = None
				text += content
				preview.update(text)
	finally:
		# a cancel or a dropped stream must not leave the step spinning
		if thinking_since is not None:
			ctx.events.finish_step(thinking, started=thinking_since)
		# The buffer only serves mid-build refreshes; once this function returns the
		# draft is persisted (or the turn failed/cancelled) and the DB is the truth.
		clear_stream_buffer(ctx.workspace.page_id)
	return text, finish_reason, stopped
