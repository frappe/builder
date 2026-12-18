"""Consolidated LLM adapter for Builder AI.

This is the ONLY place that knows about provider-specific quirks. The agent
loop and tools talk to LLMs exclusively through the functions defined here.
"""

import json
import logging
from typing import ClassVar

import frappe
from frappe import _

from builder.ai.models import ModelRegistry
from builder.ai.site_key import Charge, UsageLimitError, scrub_exception

# Sent for a provider with no key of its own (as presets.verify_key does): a
# keyless gateway (Ollama, vLLM) ignores it, anything else rejects it.
NO_KEY = "not-needed"

logger = frappe.logger("builder.ai.llm")
logger.setLevel(logging.INFO)


# Transient failures worth retrying a streaming round: rate limits, 5xx, and
# connection/stream drops (incl. mid-stream resets). Matched by class name across the
# exception's MRO so subclasses — and both litellm and raw httpx transport errors — are
# covered without version-pinning exact types. Permanent errors (auth, bad request,
# content policy, not found) are deliberately absent: retrying them only burns tokens.
TRANSIENT_ERROR_NAMES = frozenset(
	{
		"RateLimitError",
		"Timeout",
		"TimeoutError",
		"APITimeoutError",
		"APIConnectionError",
		"InternalServerError",
		"ServiceUnavailableError",
		"RemoteProtocolError",
		"ReadError",
		"ReadTimeout",
		"ConnectError",
		"ConnectionError",
		"ChunkedEncodingError",
		"ProtocolError",
	}
)


# Failures the user can fix themselves, by class name (same MRO match as is_retryable).
# Fixed wording only: the provider's own message can carry keys or internal ids.
USER_FIXABLE_ERRORS = {
	"AuthenticationError": "The AI provider rejected the API key. Change it with /providers.",
	"PermissionDeniedError": "The AI provider refused this request for your account. Check the key's access with /providers.",
	"NotFoundError": "The selected model isn't available from its provider. Pick another with /model.",
	"ContextWindowExceededError": "This conversation is too long for the selected model. Start a new chat with /new, or pick a model with a larger context.",
	"ContentPolicyViolationError": "The AI provider declined this request under its content policy.",
	"RateLimitError": "The AI provider is limiting requests right now. Wait a minute and try again.",
	"ServiceUnavailableError": "The AI provider can't serve this model right now. Try again shortly, or pick another with /model.",
	"CodexCredentialError": "The ChatGPT sign-in is missing or has expired. Sign in with ChatGPT again from /providers.",
}
# litellm raises a plain APIError for 402, so it is matched by status rather than class
PAYMENT_FAILURE = "The AI provider won't take this request: the account is out of credit or has a billing problem. Check it, or pick another model with /model."
GENERIC_FAILURE = "Something went wrong while building your changes. Please try again."

# How litellm reports a model declining to go on (Anthropic's stop_reason "refusal": its safety
# classifiers stopped the reply, which can happen mid-stream).
REFUSED = "content_filter"
REFUSAL_NOTE = (
	"I had to stop there: the AI provider's safety checks declined this request, so nothing more was "
	"changed. If that looks like a mistake, rephrase what you'd like and try again, or pick another "
	"model with /model."
)


class Refused(Exception):
	"""A model stopped with a refusal. Not a failure of Builder's: the turn ends, saying so."""


def user_facing_error(exc: BaseException) -> str:
	"""A fixed, safe message for a failed turn: actionable when the user can fix it."""
	if isinstance(exc, UsageLimitError):
		return str(exc)
	if getattr(exc, "status_code", None) == 402:
		return PAYMENT_FAILURE
	for cls in type(exc).__mro__:
		if message := USER_FIXABLE_ERRORS.get(cls.__name__):
			return message
	return GENERIC_FAILURE


def rejects_thinking(exc: BaseException) -> bool:
	"""Anthropic turned down the thinking a request sent back: a 400 naming a block or its signature.
	Its docs' recovery is to drop the blocks and ask again, which costs the model that reasoning once."""
	text = str(exc).lower()
	return getattr(exc, "status_code", None) == 400 and ("signature" in text or "thinking" in text)


def is_retryable(exc: BaseException) -> bool:
	"""True if this exception looks like a transient network/provider hiccup worth
	retrying. Walks the class MRO and matches by name (see TRANSIENT_ERROR_NAMES).
	Never the job's own timeout, whatever it is wrapped as: the job is out of time."""
	if is_job_timeout(exc):
		return False
	return any(cls.__name__ in TRANSIENT_ERROR_NAMES for cls in type(exc).__mro__)


def is_job_timeout(exc: BaseException | None) -> bool:
	"""Whether RQ's job timeout raised this. RQ raises it inside whatever the job was
	doing, often a provider's stream read, which litellm wraps as an APIConnectionError,
	so the chain is walked."""
	seen: set[int] = set()
	while exc is not None and id(exc) not in seen:
		seen.add(id(exc))
		if any(cls.__name__ == "JobTimeoutException" for cls in type(exc).__mro__):
			return True
		exc = exc.__cause__ or exc.__context__
	return False


def loads_tolerant(raw: str) -> tuple[object | None, bool]:
	"""Parse tool-call argument JSON, tolerating the malformed JSON weaker models emit
	(single-quote delimiters, unescaped quotes, trailing commas, truncated/missing
	brackets). Strict json.loads first; on failure fall back to json_repair if available.
	Returns (parsed_or_None, was_repaired)."""
	raw = (raw or "").strip()
	if not raw:
		return None, False
	try:
		return json.loads(raw), False
	except json.JSONDecodeError:
		pass
	try:
		from json_repair import repair_json

		obj = repair_json(raw, return_objects=True)
		if obj not in ("", None, [], {}):
			return obj, True
	except Exception:
		pass
	return None, False


# Token/temperature budgets per task tier.
TASK_PARAMS = {
	"simple": {"max_tokens": 1000, "temperature": 0.5},
	# a ceiling the model may not reach, but without it GPT thought less than at medium
	"complex": {"max_tokens": 40000, "temperature": 0.7, "reasoning_effort": "high"},
	"clarify": {"max_tokens": 700, "temperature": 0.1},
	# 0.7 (not 0.3): the agent tier also composes the creative option cards
	# (layout directions, font pairings) — at 0.3 every session got the same
	# three flat options and the same famous fonts. Matches the "complex"
	# generation tier, which already proves 0.7 is safe for structured output.
	# medium, not high: high added ~10s to every round, mechanical ones included,
	# with no page-quality gain the eval could see (low broke 2 of 3 builds)
	"agent": {"max_tokens": 16000, "temperature": 0.7, "reasoning_effort": "medium"},
}


class Effort:
	"""The thinking effort picked in the chat; with none, each tier keeps its own.
	Thinking counts against max_tokens and can go quiet for minutes at xhigh, so the
	deeper levels also get room left to answer, a longer stall allowance and a
	longer job."""

	LEVELS = ("low", "medium", "high", "xhigh")
	MAX_TOKENS: ClassVar[dict[str, int]] = {"high": 64000, "xhigh": 64000}
	STALL_TIMEOUT: ClassVar[dict[str, int]] = {"high": 300, "xhigh": 600}
	# A page build alone has taken over 6 minutes on Opus, and an edit round 3, so a
	# build with its scripts and checks doesn't fit the 10 minutes turns used to get.
	JOB_TIMEOUT: ClassVar[dict[str, int]] = {"high": 2400, "xhigh": 3600}
	DEFAULT_JOB_TIMEOUT = 1800
	# What a turn needs after its budget: its wrap-up, saving and the end event.
	WRAP_UP = 60

	def __init__(self, level: str | None = None):
		self.level = level if level in self.LEVELS else None

	def at_most(self, level: str | None) -> "Effort":
		"""This effort, or `level` when that is shallower. No level, or one Builder doesn't know, caps nothing."""
		if not self.level or level not in self.LEVELS:
			return self
		return Effort(min(self.level, level, key=self.LEVELS.index))

	def params(self, tier: str) -> dict:
		params = TASK_PARAMS[tier]
		if not self.level:
			return params
		max_tokens = max(params["max_tokens"], self.MAX_TOKENS.get(self.level, 0))
		return {**params, "reasoning_effort": self.level, "max_tokens": max_tokens}

	@property
	def stall_timeout(self) -> int:
		return self.STALL_TIMEOUT.get(self.level, 120)

	@property
	def job_timeout(self) -> int:
		return self.JOB_TIMEOUT.get(self.level, self.DEFAULT_JOB_TIMEOUT)

	@property
	def turn_budget(self) -> int:
		"""How long the loop works before it ends the turn itself (agent/clock.py). Short
		of the job's timeout by one stalled read and the wrap-up, so RQ never has to stop
		a turn that is only slow."""
		return self.job_timeout - self.stall_timeout - self.WRAP_UP

	@property
	def lock_ttl(self) -> int:
		"""Just past the job's own deadline, so a dead worker's locks still expire."""
		return self.job_timeout + 60


def patch_messages_for_provider(model: str, messages: list[dict]) -> None:
	"""Anthropic via OpenRouter reads cache_control from INSIDE a content block, not
	from the message level (a message-level marker is silently ignored → full input
	price every turn). Relocate each marker set by the agent loop into the message's
	last content block for Claude models; strip markers entirely for other providers
	(their caching is implicit). Mutates in place."""
	claude = "claude-" in model
	for m in messages:
		marker = m.pop("cache_control", None)
		if not marker or not claude:
			continue
		content = m.get("content")
		if isinstance(content, str) or content is None:
			m["content"] = [{"type": "text", "text": content or "", "cache_control": marker}]
		elif isinstance(content, list) and content:
			content[-1] = {**content[-1], "cache_control": marker}


def provider_kwargs(model: str) -> dict:
	"""Pin Claude calls to the Anthropic route on OpenRouter: a fallback provider
	would silently drop the cache breakpoints and re-bill the whole prefix at full
	input price on every round."""
	if model.startswith("openrouter/") and "claude-" in model:
		return {"extra_body": {"provider": {"order": ["anthropic"], "allow_fallbacks": False}}}
	return {}


def prepare_request(model: str, messages: list[dict], params: dict) -> dict:
	"""Fit one call to the API it goes to: cache markers where that API reads them, a conversation that
	ends on the user's turn for Anthropic's, and only the parameters it takes. Mutates `messages` and
	returns the parameters. `model` is the routed name (route())."""
	patch_messages_for_provider(model, messages)
	if is_anthropic_route(model):
		end_on_the_user(messages)
	return patch_params_for_provider(model, params)


def is_anthropic_route(model: str) -> bool:
	"""Whether litellm calls Anthropic's own Messages API for this routed name."""
	return model.startswith("anthropic/")


def on_anthropic_api(model: str) -> bool:
	"""Whether calls on `model` (a registry name) go to Anthropic's own Messages API. Only there does litellm
	hand back Claude's signed thinking and send it back as it came (see signed_thinking)."""
	return is_anthropic_route(route(model, None)[0])


def signed_thinking(delta) -> list[dict]:
	"""The whole thinking blocks a streamed chunk carries, signed, to send back unchanged on an assistant
	message's `thinking_blocks`. litellm streams each thinking block twice over: its summary piece by piece
	(no signature), then once whole with its signature. A redacted block comes whole, as encrypted data."""
	fields = getattr(delta, "provider_specific_fields", None) or {}
	blocks = getattr(delta, "thinking_blocks", None) or fields.get("thinking_blocks") or ()
	return [
		dict(block)
		for block in blocks
		if block.get("signature") or (block.get("type") == "redacted_thinking" and block.get("data"))
	]


def end_on_the_user(messages: list[dict]) -> None:
	"""Claude 4.6 and later refuse a conversation that ends on the assistant's turn (a prefill), so one
	that does (history ending on a status line, say) gets the user's go-ahead after it."""
	last = messages[-1] if messages else {}
	if last.get("role") == "assistant" and not last.get("tool_calls"):
		messages.append({"role": "user", "content": "Continue."})


def patch_params_for_provider(model: str, params: dict) -> dict:
	"""Moonshot's Kimi rejects every temperature but 1, and so does a Claude model behind a gateway
	once thinking is on, so coerce it instead of failing the whole turn over a tuning knob.
	OpenRouter takes any temperature with thinking. Anthropic's own API: anthropic_params()."""
	if is_anthropic_route(model):
		return anthropic_params(model, params)
	if model.startswith(OPENAI_RESPONSES):
		return openai_params(params)
	direct_claude = "claude-" in model and not model.startswith("openrouter/")
	needs_one = "kimi" in model or (direct_claude and params.get("reasoning_effort"))
	if needs_one and params.get("temperature") not in (None, 1):
		params = {**params, "temperature": 1}
	if direct_claude and params.get("reasoning_effort") and thinks_adaptively(model):
		params = {**params, "thinking": SUMMARIZED_THINKING}
	return params


def openai_params(params: dict) -> dict:
	"""OpenAI's reasoning models take no temperature. litellm drops reasoning_effort for
	a model it doesn't know yet, but its Responses bridge reads one from extra_body."""
	rest = {k: v for k, v in params.items() if k not in ("temperature", "reasoning_effort")}
	effort = params.get("reasoning_effort")
	return {**rest, "extra_body": {"reasoning_effort": effort}} if effort else rest


# Newer Claude models stream empty thinking by default: minutes of silence in which
# a cancel goes unnoticed and the stall timeout fires. A summary keeps chunks coming.
SUMMARIZED_THINKING = {"type": "adaptive", "display": "summarized"}
# Sampling knobs Claude Opus 4.7 and later refuse with a 400 (and every model does on the 2026-10-21 API
# version). Claude samples at its own default instead, which is the 1 thinking needs anyway.
SAMPLING_PARAMS = ("temperature", "top_p", "top_k")
# Builder's levels as Claude's output_config.effort
CLAUDE_EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"}
# a call that names no effort (a chat title, a key check) is a small one
SMALL_CALL_EFFORT = "low"
# Claude's thinking counts against max_tokens, so even a small call leaves room to think and still answer
MIN_CLAUDE_MAX_TOKENS = 1024


def anthropic_params(model: str, params: dict) -> dict:
	"""The parameters Anthropic's own API takes for `model`, from Builder's tier parameters.

	Claude Opus 5.5 and the other newest models think on every call, adaptively, and refuse a sampling
	knob, a thinking budget and disabled thinking alike: depth is output_config.effort, whose default
	(medium on Opus 5.5) would otherwise silently lower a tier that asks for more. So no sampling knob
	is sent, thinking is adaptive with a readable summary, and every call names its effort. Both are
	set here rather than left to litellm's mapping of reasoning_effort, which follows litellm's own
	model list: for a model newer than the list it ships, it keeps the temperature the model refuses.
	Models older than Claude 4.6 still think on a budget, which litellm maps from reasoning_effort."""
	params = {k: v for k, v in params.items() if k not in SAMPLING_PARAMS}
	effort = params.pop("reasoning_effort", None)
	if not thinks_adaptively(model):
		return {**params, "reasoning_effort": effort} if effort else params
	if params.get("max_tokens"):
		params["max_tokens"] = max(params["max_tokens"], MIN_CLAUDE_MAX_TOKENS)
	level = CLAUDE_EFFORT.get(effort or "", SMALL_CALL_EFFORT)
	return {**params, "thinking": SUMMARIZED_THINKING, "output_config": {"effort": level}}


def thinks_adaptively(model: str) -> bool:
	"""Claude 4.6 and later; older models take a thinking budget instead."""
	from litellm import AnthropicConfig

	check = getattr(AnthropicConfig, "_is_adaptive_thinking_model", None)
	return bool(check and check(model, "anthropic"))


# --- provider routing --------------------------------------------------------


def provider_overrides(info: dict) -> dict:
	"""The api_base configured on the model's Builder AI Provider, if any."""
	return {"api_base": info["api_base"]} if info.get("api_base") else {}


def route(model: str, api_key: str | None) -> tuple[str, dict, str | None]:
	"""Rewrite a registry model name into the call litellm should make.

	The name is `<route prefix>/<model id>`; the provider says which litellm
	provider to hand it to and where. OpenRouter maps to itself; any
	OpenAI-compatible gateway (OpenCode, Ollama, vLLM, a private proxy) maps to
	`openai/<id>` against the provider's api_base. Unknown models pass through
	untouched, so a hand-typed name still reaches litellm.
	"""
	info = ModelRegistry.find(model)
	if not info:
		return model, {}, api_key
	prefix = info.get("route_prefix") or ""
	model_id = model[len(prefix) + 1 :] if prefix and model.startswith(f"{prefix}/") else model
	litellm_provider = info.get("litellm_provider") or prefix
	overrides = provider_overrides(info)
	fallback = api_key if uses_settings_key(info) else NO_KEY
	return litellm_model(litellm_provider, model_id, overrides), overrides, provider_api_key(info) or fallback


OPENAI_RESPONSES = "openai/responses/"


def litellm_model(provider: str, model_id: str, overrides: dict) -> str:
	"""OpenAI's own models take function tools with reasoning only on the Responses API,
	and litellm moves a call there only for the model names it already knows."""
	if provider == "openai" and not overrides.get("api_base"):
		return f"{OPENAI_RESPONSES}{model_id}"
	return f"{provider}/{model_id}"


def codex_route(model: str) -> tuple[str, str] | None:
	"""(provider row, remote model id) when this model rides the ChatGPT Codex
	backend. That backend is OAuth plus Responses SSE, which litellm cannot
	speak, so complete()/complete_with_tools() hand these to builder.ai.codex."""
	info = ModelRegistry.find(model)
	if not info or (info.get("litellm_provider") or "").lower() != "codex":
		return None
	prefix = info.get("route_prefix") or ""
	model_id = model[len(prefix) + 1 :] if prefix and model.startswith(f"{prefix}/") else model
	return info["provider"], model_id


def provider_api_key(info: dict) -> str | None:
	"""The provider's own key, when it has one."""
	provider = info.get("provider")
	if not provider:
		return None
	try:
		return frappe.get_cached_doc("Builder AI Provider", provider).resolved_key()
	except Exception:
		return None


def uses_settings_key(info: dict) -> bool:
	"""The Builder Settings key is an OpenRouter key; sent anywhere else, it goes to
	whoever runs that endpoint."""
	return info.get("litellm_provider") == "openrouter" and not info.get("api_base")


def settings_api_key() -> str | None:
	from frappe.utils.password import get_decrypted_password

	return get_decrypted_password("Builder Settings", "Builder Settings", "ai_api_key", raise_exception=False)


def resolve_api_key(model: str | None = None) -> str:
	"""The key to call `model` with: its provider's own key, else the Builder
	Settings key for a model called on OpenRouter, else NO_KEY (a local or
	self-hosted gateway needs no key at all)."""
	info = ModelRegistry.find(model) if model else None
	if info and (key := provider_api_key(info)):
		return key
	if info and not uses_settings_key(info):
		return NO_KEY
	if api_key := settings_api_key():
		return api_key
	frappe.throw(
		_("Please configure an OpenRouter API key in Settings → AI, or an API key on the model's provider")
	)


def complete(
	model: str,
	messages: list,
	params: dict,
	*,
	stream: bool,
	api_key: str | None = None,
	timeout: int = 120,
):
	"""Plain completion. Returns the response iterator when streaming, else the
	text content. Transient failures are retried by litellm (and, for streaming
	rounds, by the agent loop's own retry layer — litellm can't fall back mid-stream)."""
	if target := codex_route(model):
		from builder.ai import codex

		return codex.complete(target[1], messages, params, provider=target[0], stream=stream)
	model, overrides, api_key = route(model, api_key)
	params = prepare_request(model, messages, params)
	logger.info(
		f"LLM | model={model} stream={stream} params={params}\n"
		+ "\n".join(f"[{m['role']}] {m['content']!s}" for m in messages)
	)
	charge = Charge.open(api_key, messages, params, model=model)
	import litellm

	resp = call_metered(
		charge,
		stream,
		litellm.completion,
		model=model,
		messages=messages,
		stream=stream,
		api_key=api_key,
		drop_params=True,
		num_retries=1,
		# Read timeout (max stall between bytes, not total duration): a wedged
		# provider connection otherwise blocks the worker forever — the loop only
		# checks cancellation between chunks, so a silent stall is uncancellable.
		timeout=timeout,
		# Emit a final usage chunk while streaming so the loop can tally tokens per
		# turn (dropped automatically for providers that don't support it).
		**({"stream_options": {"include_usage": True}} if stream else {}),
		**provider_kwargs(model),
		**overrides,
		**params,
	)
	if not stream:
		content = resp.choices[0].message.content or ""
		logger.info(f"LLM response | length={len(content)}\n{content}")
		return content
	return resp


def complete_with_tools(
	model: str,
	messages: list,
	tools: list,
	params: dict,
	*,
	api_key: str | None = None,
	stream: bool = False,
	timeout: int = 120,
	cache_key: str | None = None,
):
	"""Tool-calling completion. Returns the raw response (iterator when streaming).
	Calls sharing a `cache_key` (one conversation) share a prompt cache on the codex
	route; other routes match cached prefixes without one."""
	if target := codex_route(model):
		from builder.ai import codex

		return codex.complete(
			target[1], messages, params, provider=target[0], tools=tools, stream=stream, cache_key=cache_key
		)
	model, overrides, api_key = route(model, api_key)
	params = prepare_request(model, messages, params)
	logger.info(
		f"LLM tools | model={model} stream={stream} tools={[t['function']['name'] for t in tools]}\n"
		+ "\n".join(f"[{m['role']}] {m['content']}" for m in messages)
	)
	charge = Charge.open(api_key, messages, params, tools, model=model)
	import litellm

	request = dict(
		model=model,
		messages=messages,
		tools=tools,
		stream=stream,
		api_key=api_key,
		drop_params=True,
		num_retries=1,
		timeout=timeout,  # see complete() — a stalled connection must fail, not wedge the turn
		# Final usage chunk while streaming — see complete().
		**({"stream_options": {"include_usage": True}} if stream else {}),
		**provider_kwargs(model),
		**overrides,
		**params,
	)

	def call():
		try:
			return litellm.completion(**request)
		except litellm.NotFoundError as exc:
			if not (
				model.startswith("openai/")
				and overrides.get("api_base")
				and params.get("reasoning_effort")
				and "does not serve /v1/responses" in str(exc)
			):
				raise
			# LiteLLM bridges reasoning + function tools to Responses, which some
			# chat-compatible gateways cannot serve. Keep reasoning when they can.
			logger.warning(
				"Gateway does not serve Responses; retrying the tool call without reasoning effort"
			)
			request.pop("reasoning_effort")
			return litellm.completion(**request)

	return call_metered(charge, stream, call)


def call_metered(charge: Charge | None, streaming: bool, call, /, **kwargs):
	"""Make the call, holding its cost against the site key's allowance when it is paid with that key
	(see builder/ai/site_key.py). A stream settles as it ends; anything else once it returns. An
	error loses the site key from its text, since the gateway may have echoed it."""
	try:
		resp = call(**kwargs)
	except Exception as exc:
		if charge:
			charge.settle()
		scrub_exception(exc)
		raise
	if not charge:
		return resp
	if streaming:
		return charge.stream(resp)
	charge.receive(resp)
	charge.settle()
	return resp
