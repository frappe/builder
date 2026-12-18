"""read_skill: a skill's full guide, on demand (see builder/ai/skills)."""

from typing import TYPE_CHECKING

from builder.ai.agent.artifact import may_reach_web
from builder.ai.agent.registry import Tool
from builder.ai.skills import Skills

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext


def run_read_skill(ctx: "ToolContext", args: dict) -> str:
	name = (args.get("name") or "").strip()
	if name in ctx.attached_skills:
		return f"The {name} skill is already in your context this turn."
	if guide := Skills.read(name, ctx.session_id, may_reach_web(ctx), ctx.missing_tools):
		ctx.attached_skills.add(name)
		return guide
	return f"FAILED: no skill '{name}'. Skills: {', '.join(Skills.names())}."


def describe_read_skill(ctx, args: dict) -> tuple[str, str] | None:
	if name := args.get("name"):
		skill = name.replace("-", " ").capitalize()
		return f"Reading skill: {skill}", f"Read skill: {skill}"
	return None


read_skill = Tool(
	name="read_skill",
	reads_only=True,
	describe=describe_read_skill,
	side="server",
	handler=run_read_skill,
	description=(
		"Read one of your skills, the full guide for a kind of work listed under Skills in your "
		"instructions. Read it before starting that work, in the same round as other reads."
	),
	parameters={
		"type": "object",
		"properties": {
			"name": {"type": "string", "enum": Skills.names(), "description": "The skill to read."}
		},
		"required": ["name"],
	},
)

TOOLS = [read_skill]
