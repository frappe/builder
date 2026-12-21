"""Bob's prompt eval: fixed scenarios through the real agent loop, scored without a
judge model, so a prompt change is measured before it ships.

	bench --site builder.test execute builder.ai.eval.run \\
		--kwargs "{'model': 'codex/gpt-6-luna', 'fixture': 'page-94873e7a', 'label': 'develop'}"
	bench --site builder.test execute builder.ai.eval.compare --kwargs "{'a': '<dir>', 'b': '<dir>'}"

For an A/B, run the same eval from a worktree of each branch (PYTHONPATH=<worktree>),
one after the other: clean-up deletes what the site minted since a scenario began, so
two runs on one site delete each other's tokens. The scenarios accept either edit
tool vocabulary, so an older branch scores too.

Each scenario runs on a scratch page (empty, or a copy of `fixture`, a designed page)
and everything the turn minted is deleted after, so scenarios don't leak into each
other. One run per scenario is a smoke test: pass repeat=3 before calling a close result.
"""

import json
import os
import time
from collections import Counter
from statistics import median

import frappe

from .measures import (
	PageMeasure,
	authored_text,
	card_measures,
	changed_blocks,
	motion_measures,
	read_json,
	reply_measures,
	run_measures,
	summary_line,
	write_json,
)
from .scenarios import EDITS, SCENARIOS, Scenario

# What a turn can mint site-wide; anything created during a scenario is deleted after it,
# with its scratch page (only that page: a person may be editing others meanwhile).
MINTED = ("Builder Component", "Builder Client Script", "Builder Token", "Builder AI Memory")


def run(
	model: str,
	fixture: str | None = None,
	label: str = "run",
	only=None,
	repeat: int = 1,
	out_dir=None,
	keep: bool = False,
):
	"""Run every scenario (or those named in `only`) `repeat` times, writing one JSON
	per attempt plus summary.json into `out_dir`. Returns the directory. With `keep`, the
	built pages and what they minted stay, to look at in the editor."""
	stamp = frappe.utils.now_datetime().strftime("%Y%m%d-%H%M")
	out_dir = out_dir or frappe.get_site_path("private", "bob-eval", f"{label}-{stamp}")
	os.makedirs(out_dir, exist_ok=True)
	results = []
	for scenario in SCENARIOS:
		if (only and scenario.name not in only) or (scenario.on_fixture and not fixture):
			continue
		for attempt in range(1, repeat + 1):
			result = ScenarioRun(scenario, model, fixture, out_dir, attempt, keep).execute()
			results.append(result)
			write_json(os.path.join(out_dir, f"{scenario.name}-{attempt}.json"), result)
			print(summary_line(result))  # nosemgrep
	summary_path = os.path.join(out_dir, "summary.json")
	# a rerun of some scenarios replaces just those in an earlier run's summary
	if os.path.exists(summary_path):
		ran = {r["scenario"] for r in results}
		results = [r for r in read_json(summary_path)["results"] if r["scenario"] not in ran] + results
	write_json(summary_path, {"model": model, "label": label, "results": results})
	return out_dir


def compare(a: str, b: str):
	"""Two runs side by side: per scenario, the pass count, median prompt tokens and
	rounds, how often each tool ran, and the median of each page measure."""
	arms = [(os.path.basename(d.rstrip("/")), by_scenario(d)) for d in (a, b)]
	for name in sorted(arms[0][1].keys() | arms[1][1].keys()):
		print(f"\n## {name}")  # nosemgrep
		for label, scenarios in arms:
			if results := scenarios.get(name):
				print(f"  {label}: {arm_line(results)}")  # nosemgrep


def by_scenario(out_dir: str) -> dict[str, list[dict]]:
	scenarios: dict[str, list[dict]] = {}
	for result in read_json(os.path.join(out_dir, "summary.json"))["results"]:
		scenarios.setdefault(result["scenario"], []).append(result)
	return scenarios


def arm_line(results: list[dict]) -> str:
	scored = [r for r in results if "run" in r]
	line = f"{sum(r['ok'] for r in results)}/{len(results)} pass"
	if not scored:
		return line
	line += f" | prompt {median([r['run']['prompt_tokens'] or 0 for r in scored])}"
	line += f" | rounds {median([r['run']['rounds'] for r in scored])}"
	line += f" | seconds {median([r['run'].get('seconds', 0) for r in scored])}"
	line += f" | longest output {median([r['run'].get('longest_output', 0) for r in scored])}"
	tools = Counter(tool for r in scored for tool in r["tools"])
	line += " | " + ", ".join(f"{tool} {n}" for tool, n in tools.most_common())
	if pages := [r["page"] for r in scored if r.get("page")]:
		line += " | " + " ".join(f"{k}={median([p.get(k, 0) for p in pages])}" for k in pages[0])
	if looks := [tuple(r["look"]["fonts"]) for r in scored if r.get("look")]:
		# the same pairing on every attempt is a reflex, whatever the face
		line += f" | pairings {len(set(looks))}/{len(looks)}"
	replies = [r["reply"] for r in scored]
	line += f" | reply words {median([r['words'] for r in replies])}"
	line += f" process {sum(r.get('process_talk', 0) for r in replies)}"
	line += f" pills {sum(bool(r.get('suggestions')) for r in scored)}/{len(scored)}"
	return line + f" | reply dashes {sum(r['dashes'] for r in replies)}"


class ScenarioRun:
	def __init__(
		self,
		scenario: Scenario,
		model: str,
		fixture: str | None,
		out_dir: str,
		attempt: int = 1,
		keep: bool = False,
	):
		self.scenario = scenario
		self.keep = keep
		self.attempt = attempt
		self.model = model
		self.fixture = fixture
		self.out_dir = out_dir
		# what the first turn ended on, when the scenario answers it with a follow_up
		self.first_reply: dict | None = None
		# the page a follow_up_elsewhere comes from
		self.second_page = None

	def execute(self) -> dict:
		started = frappe.utils.now_datetime()
		page = self.make_page()
		before = self.root_of(page.name)
		clock = time.monotonic()
		try:
			runner = self.run_turn(page)
			self.seconds = time.monotonic() - clock
			return self.score(runner, page, before)
		except Exception as e:
			frappe.log_error(f"Bob eval: {self.scenario.name}")
			return {
				"scenario": self.scenario.name,
				"attempt": self.attempt,
				"ok": False,
				"error": repr(e)[:500],
			}
		finally:
			self.clean_up(page.name, started)
			if self.second_page:
				frappe.delete_doc("Builder Page", self.second_page.name, force=True, ignore_permissions=True)
				frappe.db.commit()  # nosemgrep

	def make_page(self):
		blocks = None
		if self.scenario.on_fixture:
			source = frappe.db.get_value(
				"Builder Page", self.fixture, ["draft_blocks", "blocks"], as_dict=True
			)
			blocks = source.draft_blocks or source.blocks
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": f"Bob eval: {self.scenario.name}",
				"draft_blocks": blocks,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep
		return page

	def run_turn(self, page):
		from builder.ai.session import AISession

		session = AISession.create(self.model)
		runner = self.send(session, page, self.scenario.prompt)
		if self.scenario.follow_up:
			self.first_reply = self.final_reply(session.name)
			if self.scenario.follow_up_elsewhere:
				self.second_page = page = self.make_page()
			runner = self.send(session, page, self.scenario.follow_up)
		return runner

	def send(self, session, page, text: str):
		from builder.ai import llm
		from builder.ai.agent.loop import AgentRunner
		from builder.ai.agent.page.workspace import PageWorkspace
		from builder.ai.screen import ScreenContext
		from builder.ai.session import page_home

		home = page_home(page.name)
		session.append_message(
			"user", text, message_type="chat", task_type="agent", metadata={"screen_context": {"home": home}}
		)
		frappe.db.commit()  # nosemgrep
		runner = AgentRunner(
			text,
			self.model,
			llm.resolve_api_key(self.model),
			workspace=PageWorkspace(ScreenContext(home)),
			session_id=session.name,
		)
		runner.run()
		frappe.db.commit()  # nosemgrep
		return runner

	@staticmethod
	def root_of(page_id: str) -> dict:
		return json.loads(frappe.db.get_value("Builder Page", page_id, "draft_blocks") or "[{}]")[0]

	def score(self, runner, page, before: dict) -> dict:
		reply = self.final_reply(runner.session_id)
		if not runner.trace:
			# the provider refused before the first round (a rate limit, a dead key): Bob wasn't measured
			raise RuntimeError(reply.get("content") or "the turn made no model call")
		if not runner.stop_reason and reply.get("message_type") != "clarification":
			# a turn that ends on a card has no stop reason either; anything else without one crashed
			raise RuntimeError(reply.get("content") or "the turn crashed")
		tools = [tool["name"] for step in runner.trace for tool in step.get("tools") or []]
		ran = set(tools)
		expected = not self.scenario.expect_any or bool(ran & set(self.scenario.expect_any))
		forbidden = sorted(ran & set(self.scenario.forbid))
		changed = changed_blocks(before, self.root_of(page.name)) if self.scenario.on_fixture else None
		landed = not self.scenario.must_change or bool(changed)
		result = {
			"scenario": self.scenario.name,
			"attempt": self.attempt,
			"ok": expected and not forbidden and landed,
			"changed_blocks": changed,
			"missing": [] if expected else list(self.scenario.expect_any),
			"forbidden": forbidden,
			"tools": list(dict.fromkeys(tools)),
			# each call's arguments, cut short: enough to read a brief or a card
			"calls": [
				[t["name"], str(t.get("args"))[:4000]]
				for step in runner.trace
				for t in step.get("tools") or []
			],
			"tool_calls": len(tools),
			"run": run_measures(runner, self.seconds),
			"reply": reply_measures(authored_text(reply)),
			"card": card_measures(reply) if reply.get("message_type") == "clarification" else None,
			"suggestions": json.loads(reply.get("metadata_json") or "{}").get("suggestions", []),
		}
		if ran & {"generate_page", *EDITS}:
			root = self.root_of(page.name)
			tokens = dict(frappe.get_all("Builder Token", fields=["name", "value"], as_list=True))
			measure = PageMeasure(root, tokens)
			result["page"] = measure.measures()
			result["look"] = measure.look()
			result["motion"] = motion_measures(self.page_css(page.name))
			result["screenshot"] = self.screenshot(page.name)
			# the tree itself, so a page can be re-measured after its scratch page is gone
			write_json(os.path.join(self.out_dir, f"{self.scenario.name}-{self.attempt}.blocks.json"), root)
		if self.scenario.runtime and "generate_page" in ran:
			result["runtime"] = self.check_runtime(page.name)
		if first := self.first_reply:
			result["first_card"] = (
				card_measures(first) if first.get("message_type") == "clarification" else None
			)
		result["broke"] = self.broke(result)
		result["ok"] = result["ok"] and not result["broke"]
		result["reviews"] = getattr(runner, "reviews", [])
		return result

	def broke(self, result: dict) -> list[str]:
		"""What fails a turn beyond its tools: a colour question, a card longer than the
		scenario allows, or the stock look where the request left the look to Bob."""
		cards = [card for card in (result.get("card"), result.get("first_card")) if card]
		page = result.get("page") or {}
		reasons = ["colour_step"] if any(card["colour_steps"] for card in cards) else []
		if self.scenario.max_asks and any(card.get("asks", 0) > self.scenario.max_asks for card in cards):
			reasons.append("long_card")
		if self.scenario.fresh_look and (page.get("cream_ground") or page.get("reflex_faces")):
			reasons.append("stock_look")
		return reasons

	def check_runtime(self, page_id: str) -> dict:
		from .runtime import RuntimeCheck

		prefix = os.path.join(self.out_dir, f"{self.scenario.name}-{self.attempt}")
		try:
			return RuntimeCheck(page_id, prefix).run()
		except Exception as e:
			return {"error": repr(e)[:300]}

	def final_reply(self, session_id: str) -> dict:
		rows = frappe.get_all(
			"Builder AI Message",
			{"session": session_id, "role": "assistant"},
			["content", "message_type", "metadata_json"],
			order_by="creation desc",
			limit=1,
		)
		return rows[0] if rows else {}

	def screenshot(self, page_id: str) -> str | None:
		from builder.ai.agent.tools.preview import render_page_image

		try:
			image = render_page_image(frappe.get_doc("Builder Page", page_id))
		except Exception:
			return None
		path = os.path.join(self.out_dir, f"{self.scenario.name}-{self.attempt}.webp")
		with open(path, "wb") as f:  # nosemgrep
			f.write(image)
		return path

	def page_css(self, page_id: str) -> str:
		scripts = frappe.get_all(
			"Builder Page Client Script", {"parent": page_id}, pluck="builder_script", ignore_permissions=True
		)
		return "\n".join(
			frappe.get_all(
				"Builder Client Script",
				{"name": ["in", scripts or [""]], "script_type": "CSS"},
				pluck="script",
			)
		)

	def clean_up(self, page_id: str, since):
		frappe.db.rollback()
		if self.keep:
			frappe.db.set_value(
				"Builder Page",
				page_id,
				"page_title",
				f"Bob eval: {self.scenario.name} ({self.out_dir.rsplit('/', 1)[-1]})",
			)
			frappe.db.commit()  # nosemgrep
			return
		frappe.delete_doc("Builder Page", page_id, force=True, ignore_permissions=True)
		for doctype in MINTED:
			for name in frappe.get_all(doctype, {"creation": [">=", since]}, pluck="name"):
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
		frappe.db.commit()  # nosemgrep
