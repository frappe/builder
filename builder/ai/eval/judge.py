"""A blind, pairwise model judge: two runs of one scenario (a baseline and a candidate: two
branches, two effort levels) compared from their built pages' screenshots alone.

The judge gets the request and the two pages as Page A and Page B, never which run made which,
and picks on a short rubric. Every pair is judged twice, once in each order, the order of the two
calls itself random: a judge that favours whichever page it sees first then cancels out to a tie.
A criterion is won only where both readings lean the candidate's way, or one does and the other
ties."""

import base64
import io
import random
import re

from builder.ai import llm

from .measures import allowance_tokens

CRITERIA = {
	"fit": "fit: the page carries what the request asks for (its facts, sections and links), in the tone "
	"it asks for",
	"craft": "craft: the visual design (hierarchy, spacing, type, imagery), with a look that suits the "
	"subject rather than a template's",
	"readability": "readability: all the text reads easily (size, contrast, line length, nothing laid "
	"over it)",
	"mobile": "mobile: the phone layout holds up, with nothing cut off, cramped, overflowing or overlapping",
}
BRIEF = """Two versions of a website builder each built a page for the same request. From the \
screenshots alone, judge which page serves the person who asked better.

The request:
<request>
{request}
</request>

Judge on:
{criteria}

Neither page is the reference: weigh each against the request. Call a tie only where you can't \
separate them."""
# Claude bills an image ceil(w/28) * ceil(h/28) tokens, so the native 1280px capture would cost the
# judge ~10k a page. At 0.7 (body text ~11px, still legible) a 2000px tile is ~2.3k; the phone at
# 0.8 ~0.9k. The tile counts cover the whole 8000px capture. Width, most tiles, caption:
VIEWS = {"desktop": (896, 3, "desktop, 1280px wide"), "mobile": (312, 4, "phone, 390px wide")}
TILE_HEIGHT = 2000
# thinking counts against it
MAX_TOKENS = 8000
LEAN = {"candidate": 1, "baseline": -1, "tie": 0}


class PairJudge:
	def __init__(self, model, rng: random.Random | None = None):
		# anything with ask(messages) -> (reply text, usage): JudgeModel, or a fake in tests
		self.model = model
		self.rng = rng or random.Random()

	def judge(self, request: str, baseline: dict[str, str], candidate: dict[str, str]) -> dict:
		"""The candidate's win, tie or loss against the baseline, overall and on each criterion,
		with both readings' reasons. `baseline` and `candidate` map a viewport to its screenshot;
		the phone counts only when both runs have one."""
		views = [view for view in VIEWS if view in baseline and view in candidate]
		criteria = [c for c in CRITERIA if c != "mobile" or "mobile" in views]
		pages = {"baseline": Screens(baseline), "candidate": Screens(candidate)}
		orders = [("baseline", "candidate"), ("candidate", "baseline")]
		self.rng.shuffle(orders)
		readings = [self.read(request, order, pages, views, criteria) for order in orders]
		return verdict(readings, criteria)

	def read(self, request: str, order: tuple, pages: dict, views: list, criteria: list) -> dict:
		"""One call: the pages in `order` as A and B, the picks put back in the runs' names."""
		content = prompt(request, [pages[side] for side in order], views, criteria)
		reply, usage = self.model.ask([{"role": "user", "content": content}])
		reading = {"order": list(order), "tokens": allowance_tokens(usage) or 0}
		picks = parse_picks(reply, criteria)
		if picks is None:
			return reading | {"error": reply[:300]}
		names = dict(zip("AB", order, strict=True))
		return reading | {
			"picks": {key: names.get(pick, "tie") for key, (pick, _) in picks.items()},
			"why": {key: name_pages(why, names) for key, (_, why) in picks.items()},
		}


class JudgeModel:
	"""The model asked through Builder's own llm helpers, streamed so its usage comes back."""

	def __init__(self, model: str, effort: str = "medium"):
		self.model = model
		self.effort = effort

	def ask(self, messages: list[dict]) -> tuple[str, dict]:
		from builder.ai.site_key import cache_write_tokens, cached_prompt_tokens

		params = {"max_tokens": MAX_TOKENS, "reasoning_effort": self.effort}
		stream = llm.complete(
			self.model, messages, params, stream=True, api_key=llm.resolve_api_key(self.model)
		)
		reply, usage = "", {}
		for chunk in stream:
			if reported := getattr(chunk, "usage", None):
				usage = {
					"prompt_tokens": getattr(reported, "prompt_tokens", 0) or 0,
					"completion_tokens": getattr(reported, "completion_tokens", 0) or 0,
					"cached_tokens": cached_prompt_tokens(reported),
					"cache_write_tokens": cache_write_tokens(reported)[0],
				}
			if chunk.choices and (text := getattr(chunk.choices[0].delta, "content", None)):
				reply += text
		return reply, usage


class Screens:
	"""One run's screenshots of a page, as the judge is shown them."""

	def __init__(self, paths: dict[str, str]):
		self.paths = paths
		self.tiles: dict[str, list[str]] = {}

	def parts(self, view: str) -> list[str]:
		"""The page top to bottom at the judge's scale, in tiles, as data URLs."""
		if view not in self.tiles:
			self.tiles[view] = self.cut(view)
		return self.tiles[view]

	def cut(self, view: str) -> list[str]:
		from PIL import Image

		from builder.ai.agent.tools.preview import content_height

		width, most, _ = VIEWS[view]
		with Image.open(self.paths[view]) as image:
			page = image.convert("RGB")
		page = page.crop((0, 0, page.width, max(content_height(page), 1)))
		page = page.resize((width, max(round(page.height * width / page.width), 1)))
		tops = range(0, page.height, TILE_HEIGHT)[:most]
		return [data_url(page.crop((0, top, width, min(top + TILE_HEIGHT, page.height)))) for top in tops]


def prompt(request: str, pages: list[Screens], views: list[str], criteria: list[str]) -> list[dict]:
	lines = "\n".join(f"- {CRITERIA[key]}" for key in criteria)
	parts = [text_part(BRIEF.format(request=request, criteria=lines))]
	for letter, page in zip("AB", pages, strict=True):
		for view in views:
			parts.append(text_part(f"Page {letter}, {VIEWS[view][2]}, top to bottom:"))
			parts += [{"type": "image_url", "image_url": {"url": url}} for url in page.parts(view)]
	keys = ", ".join(
		f'"{key}": {{"pick": "A" | "B" | "tie", "why": "<one line>"}}' for key in [*criteria, "overall"]
	)
	parts.append(
		text_part(
			'Answer with JSON only, one line of reason each, naming the pages only as "Page A" and '
			f'"Page B": {{{keys}}}'
		)
	)
	return parts


def parse_picks(reply: str, criteria: list[str]) -> dict[str, tuple[str, str]] | None:
	"""Each criterion's (pick, reason) off the judge's JSON; None when any pick is missing or
	isn't A, B or tie, since a reading with a hole can't be set against the other order's."""
	data, _ = llm.loads_tolerant(reply[reply.find("{") : reply.rfind("}") + 1])
	if not isinstance(data, dict):
		return None
	picks = {}
	for key in [*criteria, "overall"]:
		entry = data.get(key) if isinstance(data.get(key), dict) else {}
		pick = {"a": "A", "b": "B", "tie": "tie"}.get(str(entry.get("pick", "")).strip().lower())
		if not pick:
			return None
		picks[key] = (pick, " ".join(str(entry.get("why") or "").split()))
	return picks


def verdict(readings: list[dict], criteria: list[str]) -> dict:
	"""Both readings, set against each other: the candidate's win, tie or loss on each key."""
	tokens = sum(reading["tokens"] for reading in readings)
	if errors := [reading["error"] for reading in readings if "error" in reading]:
		return {"verdict": "error", "error": errors[0], "tokens": tokens, "readings": readings}
	leans = {key: sum(LEAN[r["picks"][key]] for r in readings) for key in [*criteria, "overall"]}
	outcome = {key: "win" if lean > 0 else "loss" if lean < 0 else "tie" for key, lean in leans.items()}
	return {
		"verdict": outcome.pop("overall"),
		"criteria": outcome,
		"why": [reading["why"]["overall"] for reading in readings],
		"tokens": tokens,
		"readings": readings,
	}


def name_pages(why: str, names: dict[str, str]) -> str:
	"""A reason in the runs' names, once the reading is unblinded."""
	return re.sub(r"\bPage ([AB])\b", lambda m: names[m.group(1)], why)


def text_part(text: str) -> dict:
	return {"type": "text", "text": text}


def data_url(image) -> str:
	buffer = io.BytesIO()
	image.save(buffer, "WEBP", quality=80)
	return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode()
