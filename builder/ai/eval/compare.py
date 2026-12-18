"""Two eval runs side by side, a baseline `a` and a candidate `b` (two branches, or two effort
levels, run on one site): per scenario, the passes, intent-check hits, the judge's verdicts on the
candidate, and token use.

	bench --site builder.test execute builder.ai.eval.compare \\
		--kwargs "{'a': 'medium', 'b': 'high', 'judge': True}"

`a` and `b` name a run folder by path, by its name under the site's private/bob-eval, or by the
label it ran with (that label's latest run). Intent checks score again from each attempt's saved
page text with the scenarios' current asks, so an older run scores on an ask added since (from its
block tree, if it predates the saved text). Only the judge spends tokens: two calls per pair of
attempts (attempt n of each run). Its verdicts are kept in the candidate's folder as
judged-vs-<baseline>.json and reused while the screenshots are unchanged; delete it to judge again.

Another arm, such as Claude Code driving Builder through the MCP connector (frappe/builder#1188),
compares the same way once it writes a run folder like run() does:
- summary.json, {"model", "label", "results"}: per attempt, "scenario" (a name in scenarios.py),
  "attempt", "ok", and "run" with "prompt_tokens" (cache reads and writes included),
  "completion_tokens", "cached_tokens" and "cache_write_tokens", from the session's usage report;
- the page it built, saved by capture.PageCapture(page_id, folder, "<scenario>-<attempt>").save().
Its driver would make a scratch page per scenario as ScenarioRun.make_page does, hand the prompt
(and the follow_up) to `claude -p` with the connector on that site and page, then capture the page.
"""

import os
import random
import re
from collections import Counter
from statistics import median

import frappe

from .capture import TEXT, saved_shots
from .intent import PageText
from .judge import JudgeModel, PairJudge
from .measures import allowance_tokens, read_json, write_json
from .scenarios import SCENARIOS

SCENARIO = {scenario.name: scenario for scenario in SCENARIOS}


def compare(
	a: str,
	b: str,
	judge: bool = False,
	judge_model: str | None = None,
	effort: str = "medium",
	seed: int | None = None,
	only=None,
):
	"""Print each scenario's line per run, then the summary table and the judge's reasons. With
	`judge`, pairs not judged yet go to `judge_model` (by default the model `b` ran on), those of
	the scenarios named in `only` if it is given."""
	baseline, candidate = RunFolder.find(a), RunFolder.find(b)
	comparison = Comparison(baseline, candidate)
	for name in comparison.names:
		print(f"\n## {name}")  # nosemgrep
		for run in (baseline, candidate):
			if results := run.scenarios.get(name):
				print(f"  {run.name}: {arm_line(results)}")  # nosemgrep
	if judge:
		model = JudgeModel(judge_model or candidate.model, effort)
		comparison.judge(PairJudge(model, random.Random(seed)), only)
	print("\n" + comparison.table())  # nosemgrep
	if reasons := comparison.reasons():
		print("\n" + reasons)  # nosemgrep


class RunFolder:
	"""One eval run on disk: summary.json, and what each attempt's built page saved beside it."""

	def __init__(self, path: str):
		self.path = path.rstrip("/")
		self.name = os.path.basename(self.path)
		summary = read_json(os.path.join(self.path, "summary.json"))
		self.model = summary.get("model")
		self.effort = summary.get("effort")
		self.scenarios: dict[str, list[dict]] = {}
		for result in summary["results"]:
			self.scenarios.setdefault(result["scenario"], []).append(result)

	@classmethod
	def find(cls, ref: str, root: str | None = None) -> "RunFolder":
		root = root or frappe.get_site_path("private", "bob-eval")
		for path in (ref, os.path.join(root, ref)):
			if os.path.isfile(os.path.join(path, "summary.json")):
				return cls(path)
		# run() names a folder <label>-<YYYYmmdd-HHMM>, so a label's latest run sorts last
		label = re.compile(re.escape(ref) + r"-\d{8}-\d{4}")
		runs = sorted(n for n in (os.listdir(root) if os.path.isdir(root) else []) if label.fullmatch(n))
		if not runs:
			raise FileNotFoundError(f"No eval run {ref!r}, as a path, a run in {root} or a label")
		return cls(os.path.join(root, runs[-1]))

	def intent(self, result: dict) -> dict | None:
		"""The attempt's intent checks against its scenario's current asks. A turn that built no
		page misses every ask: the request wanted one."""
		scenario = SCENARIO.get(result["scenario"])
		if not scenario:
			return result.get("intent")
		page = self.page_text(stem(result))
		return page.check(scenario.intent) if page else PageText("", []).check(scenario.intent)

	def page_text(self, name: str) -> PageText | None:
		text, blocks = (os.path.join(self.path, name + suffix) for suffix in (TEXT, ".blocks.json"))
		if os.path.isfile(text):
			return PageText.from_dict(read_json(text))
		return PageText.from_blocks(read_json(blocks)) if os.path.isfile(blocks) else None

	def shots(self, result: dict) -> dict[str, str]:
		return saved_shots(self.path, stem(result))


class Comparison:
	"""The two runs scenario by scenario, the candidate judged against the baseline."""

	def __init__(self, baseline: RunFolder, candidate: RunFolder):
		self.baseline = baseline
		self.candidate = candidate
		self.names = sorted(baseline.scenarios.keys() | candidate.scenarios.keys())
		self.verdicts_path = os.path.join(candidate.path, f"judged-vs-{baseline.name}.json")
		self.saved = read_json(self.verdicts_path) if os.path.isfile(self.verdicts_path) else {}
		self.failed: dict[str, dict] = {}
		# Allowance-weighted only when every attempt of both runs recorded its cache split: one that
		# didn't would count its cached reads at full price and look dearer than it was.
		scored = [
			r for run in (baseline, candidate) for rs in run.scenarios.values() for r in rs if "run" in r
		]
		self.weighted = all(allowance_tokens(r["run"]) is not None for r in scored)

	def judge(self, judge: PairJudge, only=None):
		"""Judge each pair (of the scenarios in `only`, if given) without a verdict for its current
		screenshots, saving as it goes. A failed call isn't saved, so the next compare retries it."""
		done = self.verdicts()
		for key, name, stamp, base, cand in self.pairs():
			if key in done or (only and name not in only):
				continue
			try:
				found = judge.judge(SCENARIO[name].request, base, cand)
			except Exception as e:
				found = {"verdict": "error", "error": repr(e)[:300], "tokens": 0}
			found |= {"scenario": name, "stamp": stamp}
			if found["verdict"] == "error":
				self.failed[key] = found
				continue
			self.saved[key] = found
			write_json(self.verdicts_path, self.saved)

	def pairs(self):
		"""(key, scenario, stamp, baseline shots, candidate shots) for attempt n of each run, where
		both built a page. The stamp, the screenshots' times, tells a verdict on a rerun's pages."""
		for name in self.names:
			if name not in SCENARIO:
				continue
			base = {r["attempt"]: self.baseline.shots(r) for r in self.baseline.scenarios.get(name, [])}
			cand = {r["attempt"]: self.candidate.shots(r) for r in self.candidate.scenarios.get(name, [])}
			for attempt in sorted(base.keys() & cand.keys()):
				if "desktop" in base[attempt] and "desktop" in cand[attempt]:
					stamp = [os.path.getmtime(shots["desktop"]) for shots in (base[attempt], cand[attempt])]
					yield f"{name}-{attempt}", name, stamp, base[attempt], cand[attempt]

	def verdicts(self) -> dict[str, dict]:
		"""The verdicts on the runs' pages as they are now, failed calls included."""
		current = {key: stamp for key, _, stamp, _, _ in self.pairs()}
		kept = {key: v for key, v in self.saved.items() if v.get("stamp") == current.get(key)}
		return kept | {key: v for key, v in self.failed.items() if key in current}

	def table(self) -> str:
		basis = "allowance-weighted" if self.weighted else "prompt + completion, no cache split"
		lines = [
			f"a: {describe(self.baseline)}",
			f"b: {describe(self.candidate)}",
			f"tokens: median per attempt, {basis}",
			"",
			"| scenario | pass a | pass b | intent a | intent b | judge b vs a | tokens a | tokens b |",
			"|---|---|---|---|---|---|---|---|",
		]
		verdicts = self.verdicts()
		rows = [self.row(name, verdicts) for name in self.names]
		lines += [table_line(row) for row in rows]
		lines.append(table_line(total(rows)))
		return "\n".join(lines)

	def row(self, name: str, verdicts: dict[str, dict]) -> dict:
		row = {"scenario": name}
		for side, run in (("a", self.baseline), ("b", self.candidate)):
			results = run.scenarios.get(name, [])
			scored = [r for r in results if "run" in r]
			checks = [check for r in scored if (check := run.intent(r))]
			row[f"pass {side}"] = [sum(bool(r.get("ok")) for r in results), len(results)]
			row[f"intent {side}"] = [
				sum(len(c["hits"]) for c in checks),
				sum(len(c["hits"]) + len(c["misses"]) for c in checks),
			]
			row[f"tokens {side}"] = median([self.tokens(r["run"]) for r in scored]) if scored else None
		row["judge"] = Counter(v["verdict"] for v in verdicts.values() if v["scenario"] == name)
		return row

	def tokens(self, run: dict) -> int:
		if self.weighted:
			return allowance_tokens(run)
		return (run.get("prompt_tokens") or 0) + (run.get("completion_tokens") or 0)

	def reasons(self) -> str:
		"""Each verdict with the judge's overall reason from both readings, and what it cost."""
		verdicts = self.verdicts()
		lines = []
		for key, v in sorted(verdicts.items()):
			if v["verdict"] == "error":
				lines.append(f"- {key}: error, {v['error']}")
				continue
			criteria = ", ".join(f"{criterion} {outcome}" for criterion, outcome in v["criteria"].items())
			lines.append(f"- {key}: {v['verdict']} ({criteria}). " + " / ".join(v["why"]))
		if lines:
			spent = sum(v.get("tokens") or 0 for v in verdicts.values())
			lines.append(f"judge: {len(verdicts)} pairs, {spent:,} tokens (allowance-weighted)")
		return "\n".join(lines)


def describe(run: RunFolder) -> str:
	return f"{run.name} ({run.model}, effort {run.effort or 'per tier'})"


def stem(result: dict) -> str:
	return f"{result['scenario']}-{result['attempt']}"


def total(rows: list[dict]) -> dict:
	"""The sums; tokens only over scenarios both runs measured, or a run that skipped one looks cheap."""
	both = [row for row in rows if row["tokens a"] is not None and row["tokens b"] is not None]
	summed = {"scenario": "**total**", "judge": sum((row["judge"] for row in rows), Counter())}
	for key in ("pass a", "pass b", "intent a", "intent b"):
		summed[key] = [sum(row[key][0] for row in rows), sum(row[key][1] for row in rows)]
	for key in ("tokens a", "tokens b"):
		summed[key] = sum(row[key] for row in both) if both else None
	return summed


def table_line(row: dict) -> str:
	judged = row["judge"]
	judge = f"{judged['win']}W {judged['tie']}T {judged['loss']}L" if judged else "-"
	if judged.get("error"):
		judge += f" ({judged['error']} failed)"
	cells = [
		row["scenario"],
		*(fraction(row[key]) for key in ("pass a", "pass b", "intent a", "intent b")),
		judge,
		*(thousands(row[key]) for key in ("tokens a", "tokens b")),
	]
	return "| " + " | ".join(cells) + " |"


def fraction(pair: list[int]) -> str:
	return f"{pair[0]}/{pair[1]}" if pair[1] else "-"


def thousands(tokens) -> str:
	return "-" if tokens is None else f"{tokens / 1000:.0f}k"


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
