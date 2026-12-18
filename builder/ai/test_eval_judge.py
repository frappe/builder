import base64
import io
import json
import os
import random
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from frappe.tests import UnitTestCase
from PIL import Image

from builder.ai.eval.intent import PageText
from builder.ai.eval.judge import JudgeModel, PairJudge
from builder.ai.eval.measures import allowance_tokens, write_json

RED, BLUE = (200, 40, 40), (40, 40, 200)
USAGE = {"prompt_tokens": 9000, "completion_tokens": 400, "cached_tokens": 0, "cache_write_tokens": 0}


class FakeJudgeModel:
	"""Picks the page it is shown in the colour it likes; liking none, whichever page comes first."""

	def __init__(self, likes=None, reply: str | None = None):
		self.likes = likes
		self.reply = reply
		self.calls: list[list[dict]] = []

	def ask(self, messages: list[dict]) -> tuple[str, dict]:
		parts = messages[0]["content"]
		self.calls.append(parts)
		if self.reply is not None:
			return self.reply, USAGE
		pick = "A" if self.likes in (None, colour_of_first_image(parts)) else "B"
		keys = re.findall(r'"(\w+)": \{"pick"', parts[-1]["text"])
		why = f"Page {pick} sets the classes and prices out plainly"
		return json.dumps({key: {"pick": pick, "why": why} for key in keys}), USAGE


class TestIntentChecks(UnitTestCase):
	def test_reads_what_a_visitor_sees_and_where_its_links_go(self):
		markup = (
			"<html><head><title>Bob eval: brief-build</title><style>.price{color:red}</style></head>"
			"<body><h1>Kiln &amp; Clay</h1><script>const price = '₹9,999'</script>"
			"<p>Wheel throwing</p><a href='https://github.com/kiln/clay'>Code</a></body></html>"
		)

		page = PageText.from_html(markup)

		self.assertEqual(
			page.check(("Kiln & Clay", "Wheel throwing", "9,999", "brief-build"))["misses"],
			["9,999", "brief-build"],
		)
		self.assertEqual(page.links, ["https://github.com/kiln/clay"])

	def test_matches_a_fact_however_the_page_writes_it(self):
		page = PageText("Kiln and Clay · Hand-building ₹2800 · Tue–Sun, 10 AM – 8 p.m. · Kids’ Clay Club", [])

		check = page.check(
			(
				"Kiln & Clay",
				"2,800",
				"10am|10:00",
				"8pm|20:00",
				"Kids' clay club",
				"Hand building|Hand-building",
			)
		)

		self.assertEqual(check["misses"], [])

	def test_a_word_ask_matches_only_from_the_start_of_a_word(self):
		page = PageText("Glazes from ₹12,800 a term", [])

		self.assertTrue(page.says("glaze"))
		self.assertFalse(page.says("2,800"))
		self.assertTrue(page.says("12,800"))

	def test_a_link_ask_reads_where_links_go_not_their_text(self):
		page = PageText("Find us on GitHub", ["https://github.com/tracebit/tracebit"])

		check = page.check(("href:github.com", "href:instagram.com", "@tracebit|href:github.com/tracebit"))

		self.assertEqual(check["misses"], ["href:instagram.com"])

	def test_a_run_saved_before_the_page_text_reads_its_block_tree(self):
		root = {
			"element": "div",
			"children": [
				{"element": "h1", "innerHTML": "Kiln &amp; Clay"},
				{"element": "a", "innerHTML": "Book", "attributes": {"href": "https://wa.me/919822011223"}},
			],
		}

		page = PageText.from_blocks(root)

		self.assertTrue(page.says("Kiln & Clay") and page.says("href:wa.me/919822011223"))

	def test_a_scenario_without_asks_reports_nothing(self):
		self.assertIsNone(PageText("anything", []).check(()))


class TestAllowanceTokens(UnitTestCase):
	def test_weighs_cache_reads_and_writes_as_the_allowance_does(self):
		run = {
			"prompt_tokens": 100_000,
			"cached_tokens": 80_000,
			"cache_write_tokens": 10_000,
			"completion_tokens": 2000,
		}

		self.assertEqual(allowance_tokens(run), 10_000 + 8000 + 12_500 + 2000)
		self.assertIsNone(allowance_tokens({"prompt_tokens": 100_000, "completion_tokens": 2000}))


class TestPairJudge(UnitTestCase):
	def setUp(self):
		self.folder = tempfile.mkdtemp()
		self.red = screenshots(self.folder, "baseline-run", RED)
		self.blue = screenshots(self.folder, "candidate-run", BLUE)

	def judge(self, model, baseline=None, candidate=None) -> dict:
		return PairJudge(model, random.Random(7)).judge(
			"Build Kiln & Clay's page.", baseline or self.red, candidate or self.blue
		)

	def test_a_judge_that_favours_whichever_page_comes_first_comes_out_even(self):
		found = self.judge(FakeJudgeModel())

		self.assertEqual(found["verdict"], "tie")
		self.assertEqual(set(found["criteria"].values()), {"tie"})

	def test_a_preference_that_holds_in_both_orders_wins(self):
		model = FakeJudgeModel(likes="blue")

		found = self.judge(model)

		self.assertEqual((found["verdict"], found["criteria"]["craft"]), ("win", "win"))
		self.assertEqual(found["why"], ["candidate sets the classes and prices out plainly"] * 2)
		self.assertEqual(
			{tuple(r["order"]) for r in found["readings"]},
			{("baseline", "candidate"), ("candidate", "baseline")},
		)
		self.assertEqual(found["tokens"], 2 * 9400)

	def test_the_phone_counts_only_when_both_runs_have_a_capture(self):
		desktop_only = {"desktop": self.red["desktop"]}
		model = FakeJudgeModel(likes="blue")

		without = self.judge(model, baseline=desktop_only)
		with_phone = self.judge(model)

		self.assertNotIn("mobile", without["criteria"])
		self.assertEqual(with_phone["criteria"]["mobile"], "win")
		self.assertNotIn("phone", " ".join(texts(model.calls[0])))

	def test_the_judge_never_learns_which_run_made_a_page(self):
		model = FakeJudgeModel(likes="red")

		self.judge(model)

		said = " ".join(text for call in model.calls for text in texts(call)).lower()
		for tell in ("baseline", "candidate", "-run", self.folder.lower()):
			self.assertNotIn(tell, said)

	def test_a_reading_with_a_missing_pick_is_an_error_not_a_tie(self):
		found = self.judge(FakeJudgeModel(reply='{"fit": {"pick": "A", "why": "x"}}'))

		self.assertEqual(found["verdict"], "error")


class TestJudgeModel(UnitTestCase):
	def test_streams_the_reply_and_reads_its_usage_off_the_last_chunk(self):
		reported = SimpleNamespace(
			prompt_tokens=12_000,
			completion_tokens=800,
			prompt_tokens_details=None,
			cache_read_input_tokens=0,
			cache_creation_input_tokens=0,
		)
		chunks = [
			delta('{"overall": '),
			delta('{"pick": "A", "why": "x"}}'),
			SimpleNamespace(choices=[], usage=reported),
		]

		with (
			patch("builder.ai.eval.judge.llm.complete", return_value=iter(chunks)) as complete,
			patch("builder.ai.eval.judge.llm.resolve_api_key", return_value="key"),
		):
			reply, usage = JudgeModel("claude-opus-5-5").ask([{"role": "user", "content": "judge"}])

		self.assertEqual(reply, '{"overall": {"pick": "A", "why": "x"}}')
		self.assertEqual(allowance_tokens(usage), 12_800)
		params, kwargs = complete.call_args.args[2], complete.call_args.kwargs
		self.assertEqual((params["reasoning_effort"], kwargs["stream"]), ("medium", True))


def screenshots(folder: str, stem: str, colour: tuple) -> dict[str, str]:
	shots = {"desktop": (1280, 3000, ".webp"), "mobile": (390, 5000, ".mobile.webp")}
	paths = {}
	for view, (width, height, suffix) in shots.items():
		paths[view] = os.path.join(folder, stem + suffix)
		Image.new("RGB", (width, height), colour).save(paths[view], "WEBP")
	return paths


def colour_of_first_image(parts: list[dict]) -> str:
	url = next(part["image_url"]["url"] for part in parts if part["type"] == "image_url")
	r, _, b = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB").getpixel((0, 0))
	return "red" if r > b else "blue"


def delta(text: str) -> SimpleNamespace:
	return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))], usage=None)


def texts(parts: list[dict]) -> list[str]:
	return [part["text"] for part in parts if part["type"] == "text"]
