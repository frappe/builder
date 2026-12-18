"""Full-page generation tool.

`generate_page` is an *artifact* tool: the agent calls it with a `brief`, and the
loop hands execution to `run_generate_page`. It runs `generate_page_markup`, which
streams the page markup as content (so the canvas renders live) and returns the
client op that applies it (see agent/artifact.py), then tells the model what to do next.
"""

import json
import re
from typing import TYPE_CHECKING

import frappe

from builder.ai.agent.artifact import generate_page_markup
from builder.ai.agent.edits import composition_notes
from builder.ai.agent.page.context import render_page_context
from builder.ai.agent.registry import Tool
from builder.ai.agent.tree import WorkingTree
from builder.ai.session import AISession

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext


def run_generate_page(ctx: "ToolContext", args: dict) -> str:
	"""Run generate_page as one STEP of the turn. The generator persists the page
	server-side; point the working tree at the result so the model can read back —
	and build on — what it just made (scripts, surgical fixes, one verify pass)."""
	if missing := ctx.require_skill("new-page"):
		return missing
	ctx.clock.start_generation()
	entry = ctx.events.begin_activity("generate_page", *generate_page.step_labels(ctx, args))
	ctx.workspace.ensure_revert_snapshot()  # generation replaces the block tree
	try:
		ops = generate_page_markup(ctx, args, entry)
	finally:
		# a generation the model refused ends the turn, and must not leave its step spinning
		ctx.events.end_activity(entry)
	cut_short = AISession.notes_wanted_now(ctx.session_id)
	if not ops:
		if cut_short:
			return "The user sent a note before the page built. Read it (next message) and act on it."
		return "FAILED: generation produced nothing. Retry generate_page with a fuller brief."
	root = ops[0]["args"]["blocks"][0]
	ctx.workspace.tree = WorkingTree(root)
	# the authoritative op replaces the streamed preview on the canvas, with shared ids
	ctx.workspace.publish(ctx, ops)
	# a page built this turn gets a look before the turn ends, so a reply offered
	# earlier in the round waits too
	ctx.workspace.unreviewed_build = True
	ctx.propose_reply("")
	lead = (
		"The build stopped early for the user's note (next message), so the page holds only the "
		"sections written so far. Act on the note first, rebuilding if it changes the page; else "
		if cut_short
		else "Page generated and saved. Now "
	)
	return (
		f"{lead}finish the build: add the page scripts the brief "
		"calls for (set_page_script), preview_page it (one look shows desktop and the top of mobile) "
		"and fix what's broken with edit_page, giving your short summary as the last fix's reply: "
		"when the fixes change the look, the blocks they changed come back to you at both widths "
		"before it goes out."
		f"{script_hook_gap_note(ctx.workspace.page_id, root)}{composition_notes(root)}{dropped_lines_note(ctx)}\n"
		f"{render_page_context(root, sets=ctx.workspace.style_sets)}"
	)


def dropped_lines_note(ctx: "ToolContext") -> str:
	if not (errors := ctx.workspace.generation_errors):
		return ""
	listed = "; ".join(errors[:6])
	return (
		f"\nDROPPED LINES: {len(errors)} line(s) of the generated page did not parse ({listed}). "
		"Whatever they held is missing: put it back with edit_page."
	)


def script_hook_gap_note(page_id: str, root: dict) -> str:
	"""The class-contract check: scripts written in parallel with generation
	target class hooks the generated blocks must carry — a missing hook silently
	kills the behaviour (seen live: scripts selecting .suraj-project-card on a
	page whose blocks only carried .suraj-reveal). Compare the attached scripts'
	querySelector targets and CSS class selectors against the blocks' classes
	and tell the model NOW, while it can still patch with edit_page."""
	if not page_id:
		return ""
	names = frappe.db.get_all(
		"Builder Page Client Script",
		filters={"parent": page_id, "parenttype": "Builder Page"},
		pluck="builder_script",
	)
	if not names:
		return ""
	scripts = frappe.get_all(
		"Builder Client Script", filters={"name": ["in", names]}, fields=["script_type", "script"]
	)
	selected, runtime_added, css_used = set(), set(), set()
	for s in scripts:
		text = s.script or ""
		if s.script_type == "CSS":
			css_used.update(re.findall(r"\.([a-zA-Z][\w-]{2,})", text))
		else:
			selected.update(re.findall(r"""querySelector(?:All)?\(\s*['"]\.([\w-]+)""", text))
			# Classes the JS creates/toggles at runtime are not expected on blocks.
			runtime_added.update(re.findall(r"""classList\.(?:add|remove|toggle)\(\s*['"]([\w-]+)""", text))
			runtime_added.update(re.findall(r"""\.className\s*=\s*['"]([\w\s-]+)['"]""", text))
	blob = json.dumps(root)
	present = set(re.findall(r'"([^"]+)"', " ".join(re.findall(r'"classes":\s*\[([^\]]*)\]', blob))))
	missing_js = sorted(selected - present - runtime_added)
	missing_css = sorted(css_used - present - runtime_added - selected)[:8]
	if not missing_js and not missing_css:
		return ""
	parts = ["\nCLASS CONTRACT CHECK:"]
	if missing_js:
		parts.append(
			f"your JS selects {', '.join('.' + c for c in missing_js)} but NO block carries "
			"those classes, so that behaviour will never fire. Add each class to the intended "
			"blocks (edit_page) or rewrite the script."
		)
	if missing_css:
		parts.append(
			f"CSS rules target unused classes: {', '.join('.' + c for c in missing_css)} — "
			"apply them to the intended blocks or they are dead styling."
		)
	return " ".join(parts)


generate_page = Tool(
	name="generate_page",
	label=("Building the page", "Built the page"),
	side="server",
	artifact="page_markup",
	generator=run_generate_page,
	description=(
		"Build a complete web page from a brief and replace the entire page you're working on "
		"with it. Use it when that page is empty or the user asks for a full redesign (a "
		"separate new page is create_page). If the "
		"page must match a reference page of this site, read_page that reference this turn "
		"and carry its exact values ($token handles, font names, section structure) into "
		"the brief: a brief written from memory of a page you didn't read produces an "
		"unrelated design. Targeted edits to an existing page use the block tools "
		"(edit_page), never a regeneration."
	),
	parameters={
		"type": "object",
		"properties": {
			"brief": {
				"type": "string",
				"description": (
					"The page spec, drawn from the conversation: the design direction (layout "
					"system, signature move, imagery treatment), the brand name and one-line "
					"positioning, the section list with real copy intent, the palette and fonts "
					"(token handles plus values), and any image url marker lines. Specific enough "
					"that the generation step needn't re-infer sizes and weights from adjectives. "
					"Not markup: a separate generation step writes the page from it."
				),
			},
		},
		"required": ["brief"],
	},
)

TOOLS = [generate_page]
