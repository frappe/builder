"""Builder's MCP tools: a site's pages, for an agent that runs somewhere else and calls in (Claude through a
connector, or any MCP client). Each call is one stateless request, run as the signed-in user.

They read and write through the code Bob's own turns use (WorkingTree, EditScript, persist_page, publish_one, the
preview renderer), so page locks, revert snapshots, the hosting app's content checks and the live sync of open
editors hold the same. Nothing here calls a model: the agent on the other end does the thinking, on its own account.

`definitions()` lists them as MCP describes tools; `call(name, arguments)` runs one on this site and returns a
Result, or raises ToolError with a message for the agent; `outcome()` gives either as a reply. builder.mcp.server
serves them over HTTP."""

import frappe

from builder.mcp.tools.base import Result, Tool, ToolError
from builder.mcp.tools.guide import instructions


def tools() -> dict[str, Tool]:
	from builder.mcp.tools import guide, pages, preview, writes

	return {tool.name: tool for tool in [*pages.TOOLS, *writes.TOOLS, *preview.TOOLS, *guide.TOOLS]}


def definitions() -> list[dict]:
	return [tool.definition() for tool in tools().values()]


def call(name: str, arguments: dict | None) -> Result:
	tool = tools().get(name)
	if tool is None:
		raise ToolError(f"There is no tool {name}.")
	return tool.run(arguments or {})


def outcome(name: str, arguments: dict | None) -> dict:
	"""call() as a reply: the result ({"text", "images"}), or {"error"} for a refusal the agent can act on (a missing
	page, a permission, the hosting app's content checks), after undoing whatever the call wrote."""
	try:
		return call(name, arguments).as_dict()
	except (ToolError, frappe.ValidationError, frappe.PermissionError) as error:
		frappe.db.rollback()
		frappe.clear_messages()
		return {"error": frappe.utils.strip_html(str(error)).strip() or type(error).__name__}


__all__ = ["Result", "Tool", "ToolError", "call", "definitions", "instructions", "outcome", "tools"]
