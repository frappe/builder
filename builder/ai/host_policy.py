"""Content rules a host app adds to Builder's AI. Without a host app that defines these hooks, nothing changes.

- `builder_ai_prompt_policy`: a callable `(prompt: str) -> str | None`. It runs on every message a user sends to Bob,
  before the turn is queued. It returns the refusal the user reads, or None to let the message through.
- `builder_ai_policy_rules`: a callable `() -> str | None`. Its text goes at the end of the system prompts of Bob and
  of the page generation step."""

import frappe

from builder.ai.site_key import host_hook

PROMPT_POLICY_HOOK = "builder_ai_prompt_policy"
POLICY_RULES_HOOK = "builder_ai_policy_rules"


class PolicyRefusal(frappe.ValidationError):
	pass


def check_prompt(prompt: str | None) -> None:
	"""Stop a message the host's content policy refuses, with the host's reason."""
	if not (prompt or "").strip() or not (policy := host_hook(PROMPT_POLICY_HOOK)):
		return
	if refusal := policy(prompt):
		frappe.throw(refusal, PolicyRefusal, title=frappe._("Not allowed"))


def with_rules(system_prompt: str) -> str:
	"""`system_prompt` with the host's content rules at its end."""
	rules = (policy() if (policy := host_hook(POLICY_RULES_HOOK)) else None) or ""
	return f"{system_prompt}\n\n{rules.strip()}" if rules.strip() else system_prompt
