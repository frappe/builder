"""The AI keys that site config gives a site, and what calls with them cost.

Frappe Cloud writes `ai_keys` into a site's config (frappe.page writes it into the bench's common
config, for every site), and the Frappe provider (builder/ai/presets.py) calls models with them: through
the host's OpenAI-compatible gateway, or Anthropic's or OpenAI's own API (SiteAIKey says which). Several
keys can serve at once, one of each API (SiteAIKeys), each model on the key that lists it. A key belongs
to whoever hosts the site, not to the site: it is sent to its one API and nowhere else, it and a gateway's
address are kept out of every text a user can read, and a host app can hold what a site spends with them
to an allowance by implementing the hook `builder_ai_site_key_allowance`.

The hook names a callable that returns the allowance for the current site, or None when that site is
not metered. An allowance has:
- `reserve(tokens: int, model: str | None)`: hold `tokens` against what is left, atomically, and return
  a reservation; or raise UsageLimitError, whose message the user reads, when nothing is left. `model` is
  the name the call goes out with (anthropic/claude-opus-5-5, say), so a host can count a token of a
  dearer model for more.
- `check()`: raise that same UsageLimitError when nothing is left, holding nothing. A turn is checked
  before it is queued, since one that can only fail would still hold a worker. A turn that carries images
  is asked as a reserve() of what they cost instead, settled at once at nothing: its images are stored and
  queued only once they fit.
- `status() -> dict`: what is used and left, for the AI panel.
A reservation has `settle(usage: Usage)`, called once when the call's usage is known.

A host that counts in credits of its own can also give (each optional; Builder asks with getattr):
- on a reservation, `held_credits`: what the hold is in credits; and `settle()` may return the credits
  the call used. A turn adds them up while it runs and tells the chat (TurnCredits).
- in `status()`, `"credits": {"left", "total"}`, which the AI panel shows as it is.
- `rate(model: str) -> float | None`: what a token of `model` (the name a call goes out with) costs in
  the host's terms, next to its reference model; the model picker shows it.

A host can also cap how hard a turn paid with the key may think (site config
`builder_ai_site_key_max_effort`, see max_effort()).
"""

import hmac
import json
import math
import threading
import traceback
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import frappe

ALLOWANCE_HOOK = "builder_ai_site_key_allowance"
MAX_EFFORT_CONFIG = "builder_ai_site_key_max_effort"
ANTHROPIC = "anthropic"
OPENAI = "openai"
GATEWAY = "gateway"
# the only address an Anthropic site key is sent to, whatever else the entry or a row says
ANTHROPIC_API = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
# the only address an OpenAI site key is sent to
OPENAI_API = "https://api.openai.com/v1"
# a gateway's OpenAI-compatible API, under the host site config names
GATEWAY_BASE_PATH = "/openai/v1"
REDACTED = "[the site's AI key]"
REDACTED_GATEWAY = "[the site's AI gateway]"
# a rough count, on the high side: a held estimate that is too low lets parallel calls overspend
CHARS_PER_TOKEN = 3
# the most one image costs on Claude's high-resolution models (2576 px on the long edge): a message can carry 14
# (six images and a video's frames, builder/ai/attachments.py) and a turn replays 8 more, so an image counted low
# would leave each round holding tens of thousands of tokens too few
IMAGE_TOKENS = 4784
# what an image is charged at when a call ends without the model reporting its usage (a stopped turn, a broken
# stream): the editor sends images and video frames at most 1568 px on the long edge (frontend/src/components/
# ai/attachments.ts), and a 16:9 one costs about this on Claude (width x height / 750). Held, it is IMAGE_TOKENS.
ESTIMATED_IMAGE_TOKENS = math.ceil(1568 * 882 / 750)
# what a call may write when it sets no max_tokens
DEFAULT_COMPLETION_TOKENS = 4096


class UsageLimitError(frappe.ValidationError):
	"""The host's allowance refused a call paid with the site key. Its message is written for the user."""

	http_status_code = 429


@dataclass(frozen=True)
class Usage:
	"""What a call used. `prompt_tokens` counts every input token, those read from and written to the
	prompt cache included; `cache_write_tokens` is how many were written, `cache_write_1h_tokens` how many
	of those for an hour rather than five minutes. `measured` is False when the model reported nothing
	and this is an estimate."""

	prompt_tokens: int
	completion_tokens: int
	cached_tokens: int = 0
	measured: bool = True
	cache_write_tokens: int = 0
	cache_write_1h_tokens: int = 0


@dataclass(frozen=True)
class SiteAIKey:
	"""One `ai_keys` entry in site config: the key, and the one API it may be sent to.

	- {"provider": "anthropic", "api_key": ...}: Anthropic's own API, called natively. The key goes to
	  ANTHROPIC_API and nowhere else; an address in the entry is ignored.
	- {"provider": "openai", "api_key": ...}: OpenAI's own API, on its Responses route as a member's own
	  OpenAI key is. The key goes to OPENAI_API and nowhere else.
	- {"gateway_url": ..., "api_key": ...}, Frappe Cloud's shape ("provider" absent or "gateway"): an
	  OpenAI-compatible gateway at <gateway_url>/openai/v1, which may report the key's balance.

	Any of them may name `models`, a list of model ids: then the key offers those it lists and no other.
	"""

	provider: str
	api_key: str = field(repr=False)  # kept out of any repr of the entry
	gateway_url: str | None = None
	models: tuple[str, ...] = ()

	@classmethod
	def from_entry(cls, entry) -> "SiteAIKey | None":
		"""The key an entry describes, or None (logged) when it is incomplete or names no API Builder knows."""
		entry = entry if isinstance(entry, dict) else {}
		provider = (entry.get("provider") or GATEWAY).strip().lower()
		api_key = (entry.get("api_key") or "").strip()
		models = tuple(
			m.strip().lower() for m in entry.get("models") or () if isinstance(m, str) and m.strip()
		)
		if provider in (ANTHROPIC, OPENAI) and api_key:
			return cls(provider, api_key, models=models)
		if provider == GATEWAY and api_key and entry.get("gateway_url"):
			return cls(GATEWAY, api_key, entry["gateway_url"], models)
		frappe.logger("builder.ai.site_key").error(
			'a site config ai_keys entry needs {"provider": "anthropic" or "openai", "api_key"} or {"gateway_url", "api_key"}'
		)
		return None

	@property
	def is_anthropic(self) -> bool:
		return self.provider == ANTHROPIC

	@property
	def is_openai(self) -> bool:
		return self.provider == OPENAI

	@property
	def is_gateway(self) -> bool:
		return self.provider == GATEWAY

	@property
	def litellm_provider(self) -> str:
		"""How litellm calls it: Anthropic's own route, or the OpenAI API (OpenAI's own, or a gateway's)."""
		return "anthropic" if self.is_anthropic else "openai"

	@property
	def api_base(self) -> str:
		"""Where calls go. litellm adds /v1/messages to Anthropic's."""
		if self.is_anthropic:
			return ANTHROPIC_API
		if self.is_openai:
			return OPENAI_API
		parts = urlsplit(self.gateway_url)
		return f"{parts.scheme}://{parts.netloc}{GATEWAY_BASE_PATH}"

	def listing_request(self) -> tuple[str, dict]:
		"""The URL and headers that list the models this key may call."""
		if self.is_anthropic:
			headers = {"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION}
			return f"{ANTHROPIC_API}/v1/models?limit=1000", headers
		return f"{self.api_base}/models", {"Authorization": f"Bearer {self.api_key}"}

	@property
	def credits_url(self) -> str | None:
		"""Frappe's gateway reports the key's balance at its host's /v1/key/balance; Anthropic and OpenAI
		report none."""
		if not self.is_gateway:
			return None
		parts = urlsplit(self.gateway_url)
		return f"{parts.scheme}://{parts.netloc}/v1/key/balance"

	def hidden(self) -> list[tuple[str, str]]:
		"""What no user may read, each with what stands in for it, longest first: the key, and a gateway's
		address, which is the host's (errors name its host without the scheme). Anthropic's and OpenAI's
		are public."""
		found = [(self.api_key, REDACTED)]
		if self.is_gateway:
			parts = urlsplit(self.gateway_url)
			hosts = {a for a in (parts.netloc, parts.hostname) if a and "." in a}
			addresses = {f"{parts.scheme}://{parts.netloc}", *hosts}
			found += [(a, REDACTED_GATEWAY) for a in addresses]
		return sorted(found, key=lambda pair: len(pair[0]), reverse=True)

	def offers(self, model_id: str) -> bool:
		"""Whether `models`, when the entry names some, has this id."""
		return not self.models or model_id.lower() in self.models


@dataclass(frozen=True)
class SiteAIKeys:
	"""Every key site config gives the site: the first valid `ai_keys` entry of each API, in config order,
	so a spare key of the same API further down stays unused. A gateway serves alone, and only as the first
	entry: it lists other labs' models under its own ids, which no other key could be told apart from.
	The first key is the primary one: the Frappe provider row records its API, and a gateway's balance is
	its."""

	entries: tuple[SiteAIKey, ...] = ()

	@classmethod
	def from_entries(cls, raw_entries) -> "SiteAIKeys":
		found: list[SiteAIKey] = []
		for raw in raw_entries if isinstance(raw_entries, list | tuple) else []:
			entry = SiteAIKey.from_entry(raw)
			if not entry or any(e.provider == entry.provider for e in found):
				continue
			if entry.is_gateway and found:
				continue
			found.append(entry)
			if entry.is_gateway:
				break
		return cls(tuple(found))

	def __bool__(self) -> bool:
		return bool(self.entries)

	@property
	def primary(self) -> SiteAIKey | None:
		return self.entries[0] if self.entries else None

	@property
	def providers(self) -> tuple[str, ...]:
		return tuple(e.provider for e in self.entries)

	def for_model(self, model_id: str) -> SiteAIKey | None:
		"""The key a model is called with: the one whose `models` names it, else Anthropic's for a Claude
		model and OpenAI's for any other, else the primary (a gateway, or the only key there is)."""
		model_id = (model_id or "").lower()
		if named := [e for e in self.entries if e.models and model_id in e.models]:
			return named[0]
		wanted = ANTHROPIC if model_id.startswith("claude") else OPENAI
		return next((e for e in self.entries if e.provider == wanted), self.primary)

	def owns(self, api_key: str | None) -> bool:
		"""Whether `api_key` is one of these keys."""
		if not api_key:
			return False
		return any(hmac.compare_digest(api_key.encode(), e.api_key.encode()) for e in self.entries)

	def hidden(self) -> list[tuple[str, str]]:
		found = {pair for entry in self.entries for pair in entry.hidden()}
		return sorted(found, key=lambda pair: len(pair[0]), reverse=True)


def site_key() -> str | None:
	"""The primary key itself."""
	entry = site_entry()
	return entry.api_key if entry else None


def site_entries() -> SiteAIKeys:
	"""The site config keys. Site config cached by the request can miss a key that was just added."""
	from builder.ai.presets import get_site_ai_keys

	return get_site_ai_keys() or get_site_ai_keys(fresh=True)


def site_entry() -> SiteAIKey | None:
	"""The primary site config key."""
	return site_entries().primary


def model_entry(model_id: str) -> SiteAIKey | None:
	"""The site config key a model of the Frappe provider is called with (`model_id` without the prefix)."""
	return site_entries().for_model(model_id)


def is_site_key(api_key: str | None) -> bool:
	"""Whether a call made with `api_key` is paid with a site config key, whichever row or model led to it."""
	return site_entries().owns(api_key)


def redact(text: str) -> str:
	"""`text` without the site keys or a gateway's address, for anything a user or a log reader may see."""
	if not isinstance(text, str):
		return text
	for secret, stand_in in hidden():
		text = text.replace(secret, stand_in)
	return text


def redacted_traceback() -> str:
	"""The traceback of the exception being handled, without the site key or its gateway's address. What
	logging's exc_info prints holds the exception's text as it is."""
	return redact(traceback.format_exc())


def scrub_exception(exc: BaseException) -> BaseException:
	"""Take the site key and its gateway's address out of an exception and the ones chained to it. A
	gateway can echo the request's Authorization header in an error, and an exception's text reaches the
	chat, the error log and tracebacks."""
	if not hidden():
		return exc
	seen = set()
	pending = [exc]
	while pending:
		current = pending.pop()
		if current is None or id(current) in seen:
			continue
		seen.add(id(current))
		current.args = tuple(redact(a) for a in current.args)
		if isinstance(getattr(current, "message", None), str):
			try:
				current.message = redact(current.message)
			except AttributeError:
				pass
		# requests wraps urllib3's error, which names the host, in its args rather than its cause
		pending += [a for a in current.args if isinstance(a, BaseException)]
		pending += [current.__cause__, current.__context__]
	return exc


def hidden() -> list[tuple[str, str]]:
	"""What site config holds that no user may read (SiteAIKey.hidden, of every key), or nothing without a key."""
	return site_entries().hidden()


def allowance():
	"""The host's allowance for this site's key, or None when nothing meters it."""
	meter = host_hook(ALLOWANCE_HOOK)
	return meter() if meter else None


def host_hook(name: str):
	"""The callable the last installed app names for hook `name`, or None. Read from each app's hooks.py
	as this process imported it, not from the bench's shared hooks cache: a process started before a host
	app added the hook (a long-running scheduler, say) writes hooks without it back into that cache when a
	site's cache is cleared, which for the allowance would leave the site key unmetered."""
	found = None
	for app in frappe.get_installed_apps():
		if hooks := frappe.get_hooks(name, app_name=app):
			found = hooks[-1]
	return frappe.get_attr(found) if found else None


def allowance_status() -> dict | None:
	meter = allowance()
	return meter.status() if meter else None


def credit_rate(model: str, meter=None) -> float | None:
	"""What a token of `model` (the name a call goes out with) costs in the host's terms (its allowance's
	`rate`), or None when the host gives no rates."""
	meter = meter if meter is not None else allowance()
	rate = getattr(meter, "rate", None) if meter else None
	if not callable(rate):
		return None
	try:
		found = rate(model)
	except Exception:
		frappe.logger("builder.ai.site_key").warning(
			f"the allowance has no rate for {model}: {redacted_traceback()}"
		)
		return None
	return float(found) if is_number(found) else None


# the turn whose calls on the site keys are being counted (counting_credits), while the agent loop runs one
_turn_credits: ContextVar["TurnCredits | None"] = ContextVar("builder_ai_turn_credits", default=None)


class TurnCredits:
	"""What one turn's calls on the site keys cost in the host's credits, while it runs: `used` by the calls
	that ended, `held` by those still running (the most each can cost; what one doesn't use comes back when it
	ends). Only a host whose reservations carry `held_credits` is counted, and `reported` says a call settled
	with the credits it used. Each change goes to `notify` as {used, held, left, total}, `left` and `total`
	being the host's own (status()["credits"]) when it gives them, else None."""

	def __init__(self, notify: Callable[[dict], None] | None = None):
		self.notify = notify
		self.used = 0.0
		self.held = 0.0
		self.reported = False
		self.lock = threading.Lock()

	@property
	def used_credits(self) -> float | None:
		"""What the turn used, to 2 places, once a call reported it; else None."""
		return round(self.used, 2) if self.reported else None

	def hold(self, credits: float, meter) -> None:
		with self.lock:
			self.held += credits
		self.tell(meter)

	def settle(self, held: float, used, meter) -> None:
		with self.lock:
			self.held = max(self.held - held, 0.0)
			if is_number(used):
				self.used += used
				self.reported = True
		self.tell(meter)

	def tell(self, meter) -> None:
		if not self.notify:
			return
		update = {"used": round(self.used, 2), "held": round(self.held, 2), "left": None, "total": None}
		try:
			credits = (meter.status() or {}).get("credits") if meter else None
			if isinstance(credits, dict):
				update["left"], update["total"] = credits.get("left"), credits.get("total")
		except Exception:
			frappe.logger("builder.ai.site_key").warning(
				f"could not read the allowance: {redacted_traceback()}"
			)
		try:
			self.notify(update)
		except Exception:
			frappe.logger("builder.ai.site_key").warning(
				f"could not tell the turn's credits: {redacted_traceback()}"
			)


@contextmanager
def counting_credits(notify: Callable[[dict], None] | None = None):
	"""Count what the calls made inside cost (TurnCredits), for one turn of the agent loop. Calls made outside
	any turn (a chat's title, a key check, a page generation job) are charged as before and counted nowhere."""
	tally = TurnCredits(notify)
	token = _turn_credits.set(tally)
	try:
		yield tally
	finally:
		_turn_credits.reset(token)


def is_number(value) -> bool:
	return isinstance(value, int | float) and not isinstance(value, bool)


def max_effort(api_key: str | None) -> str | None:
	"""The deepest effort a turn paid with the site key may think at (site config
	`builder_ai_site_key_max_effort`), or None for no cap. The deepest levels hold a worker for up to an
	hour, and the host's workers serve every site's turns on its key."""
	return frappe.conf.get(MAX_EFFORT_CONFIG) if is_site_key(api_key) else None


def ensure_allowance_left(api_key: str | None, images: int = 0, model: str | None = None) -> None:
	"""Raise UsageLimitError when a call with `api_key` is paid with the site key and the host's allowance
	has nothing left. A turn that carries `images` must have room for them too: what they and an answer cost
	is held as a call to `model` (the name it goes out with) holds it, and let go at once (a host that counts
	calls counts it as one). A refused call moves no counter, so without it a turn whose first call cannot
	fit would store and queue its images as often as it is sent."""
	if not is_site_key(api_key) or not (meter := allowance()):
		return
	if images:
		meter.reserve(images * IMAGE_TOKENS + DEFAULT_COMPLETION_TOKENS, model=model).settle(Usage(0, 0))
	else:
		meter.check()


class Charge:
	"""One call paid with the site key, held against the allowance from before the request until its
	usage is known. The hold is the most the call can cost (its prompt and every token it may write),
	taken atomically, so calls started side by side cannot overspend between them. Settling swaps the
	hold for what the model reports, or for an estimate from what streamed when it reports nothing."""

	@classmethod
	def open(
		cls, api_key: str | None, messages: list, params: dict, tools: list | None = None, *, model: str
	):
		"""A charge for a call to `model` (the name it goes out with), or None when it isn't paid with
		the site key or nothing meters it. Raises UsageLimitError when the allowance is spent."""
		if not is_site_key(api_key):
			return None
		meter = allowance()
		if not meter:
			return None
		text, images = prompt_size([messages, tools or []])
		hold = text + images * IMAGE_TOKENS + int(params.get("max_tokens") or DEFAULT_COMPLETION_TOKENS)
		charge = cls(meter.reserve(hold, model=model), text + images * ESTIMATED_IMAGE_TOKENS)
		charge.count_in_turn(meter)
		return charge

	def __init__(self, reservation, prompt_estimate: int):
		self.reservation = reservation
		self.prompt_estimate = prompt_estimate
		self.answer_chars = 0
		self.answered = False
		self.reported = None
		self.settled = False
		self.tally = None
		self.held_credits = None
		self.meter = None

	def count_in_turn(self, meter) -> None:
		"""Add the hold to the running turn's credits, when a turn runs and the host counts in credits."""
		tally = _turn_credits.get()
		held = getattr(self.reservation, "held_credits", None)
		if tally is None or not is_number(held):
			return
		self.tally, self.held_credits, self.meter = tally, held, meter
		tally.hold(held, meter)

	def observe(self, chunk) -> None:
		"""Note a streamed chunk: its usage, when it is the final one, and the text it carried."""
		self.answered = True
		if usage := getattr(chunk, "usage", None):
			self.reported = usage
		for choice in getattr(chunk, "choices", None) or []:
			self.answer_chars += text_length(getattr(choice, "delta", None))

	def receive(self, response) -> None:
		"""Note a response that came back whole: its usage and the text it carried."""
		self.answered = True
		self.reported = getattr(response, "usage", None)
		for choice in getattr(response, "choices", None) or []:
			self.answer_chars += text_length(getattr(choice, "message", None))

	def settle(self, usage=None) -> None:
		"""Charge what the call used: `usage` as the model reported it, else what was observed. A call
		that failed before anything came back costs no tokens."""
		if self.settled:
			return
		self.settled = True
		used = self.reservation.settle(self.used(usage or self.reported))
		if self.tally:
			self.tally.settle(self.held_credits, used, self.meter)

	def used(self, reported) -> Usage:
		# a gateway that reports nothing can still get an empty usage object from litellm
		if reported and (getattr(reported, "prompt_tokens", 0) or getattr(reported, "completion_tokens", 0)):
			written, written_1h = cache_write_tokens(reported)
			return Usage(
				prompt_tokens=getattr(reported, "prompt_tokens", 0) or 0,
				completion_tokens=getattr(reported, "completion_tokens", 0) or 0,
				cached_tokens=cached_prompt_tokens(reported),
				cache_write_tokens=written,
				cache_write_1h_tokens=written_1h,
			)
		if not self.answered:
			return Usage(0, 0)
		return Usage(self.prompt_estimate, math.ceil(self.answer_chars / CHARS_PER_TOKEN), measured=False)

	def stream(self, stream) -> "MeteredStream":
		return MeteredStream(stream, self)


class MeteredStream:
	"""A streamed response that settles its charge once it ends, fails or is closed. Closing it closes
	the provider's stream too, which is what stops a provider billing for a cancelled turn."""

	def __init__(self, stream, charge: Charge):
		self.stream = stream
		self.chunks = iter(stream)
		self.charge = charge

	def __iter__(self):
		return self

	def __next__(self):
		try:
			chunk = next(self.chunks)
		except StopIteration:
			self.charge.settle()
			raise
		except Exception as exc:
			self.charge.settle()
			raise scrub_exception(exc)
		self.charge.observe(chunk)
		return chunk

	def close(self) -> None:
		try:
			if close := getattr(self.stream, "close", None):
				close()
		finally:
			self.charge.settle()


def text_length(part) -> int:
	"""Characters of text, reasoning and tool arguments in a message or a streamed delta."""
	texts = [getattr(part, "content", None), getattr(part, "reasoning_content", None)]
	calls = getattr(part, "tool_calls", None) or []
	texts += [getattr(getattr(c, "function", None), "arguments", None) for c in calls]
	return sum(len(t) for t in texts if isinstance(t, str))


def cached_prompt_tokens(usage) -> int:
	details = getattr(usage, "prompt_tokens_details", None)
	if cached := part(details, "cached_tokens"):
		return cached
	return getattr(usage, "cache_read_input_tokens", 0) or 0


def cache_write_tokens(usage) -> tuple[int, int]:
	"""(prompt tokens written to the cache, how many of them for an hour), as Anthropic reports them
	through litellm. A gateway that reports no writes writes nothing."""
	details = getattr(usage, "prompt_tokens_details", None)
	written = getattr(usage, "cache_creation_input_tokens", 0) or part(details, "cache_creation_tokens")
	by_ttl = part(details, "cache_creation_token_details")
	return written, min(part(by_ttl, "ephemeral_1h_input_tokens"), written)


def part(value, name: str):
	"""A field of a usage detail, which litellm hands back as an object or a dict; 0 when it is missing."""
	found = value.get(name) if isinstance(value, dict) else getattr(value, name, None)
	return found or 0


def estimate_tokens(value) -> int:
	"""Tokens in a request's messages or tools, counted from their text; an image counts IMAGE_TOKENS
	(its data URL would count as megabytes of text)."""
	text, images = prompt_size(value)
	return text + images * IMAGE_TOKENS


def prompt_size(value) -> tuple[int, int]:
	"""(tokens of text, images) in a request's messages or tools."""
	images = 0

	def strip_images(node):
		nonlocal images
		if isinstance(node, dict):
			if node.get("type") in ("image_url", "input_image"):
				images += 1
				return None
			return {k: strip_images(v) for k, v in node.items()}
		if isinstance(node, list):
			return [strip_images(v) for v in node]
		return node

	text = json.dumps(strip_images(value), default=str)
	return math.ceil(len(text) / CHARS_PER_TOKEN), images
