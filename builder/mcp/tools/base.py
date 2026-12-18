"""What every MCP tool shares: its description, the check of its arguments, its result, and how it names
a page."""

import base64
from collections.abc import Callable
from dataclasses import dataclass, field

import frappe

from builder.ai.agent.tools.query import resolve_page_reference

TYPES = {"string": str, "boolean": bool, "integer": int}


class ToolError(Exception):
	"""A call that failed for a reason the agent can act on. Its message is written for the agent."""


@dataclass
class Result:
	text: str
	# webp screenshots, top to bottom
	images: list[bytes] = field(default_factory=list)

	def as_dict(self) -> dict:
		return {
			"text": self.text,
			"images": [
				{"mimeType": "image/webp", "data": base64.b64encode(image).decode()} for image in self.images
			],
		}


@dataclass(frozen=True)
class Tool:
	name: str
	title: str
	description: str
	properties: dict
	handler: Callable[..., Result]
	required: tuple[str, ...] = ()
	read_only: bool = False
	destructive: bool = False

	def definition(self) -> dict:
		"""The tool as MCP lists it."""
		return {
			"name": self.name,
			"title": self.title,
			"description": self.description,
			"inputSchema": {
				"type": "object",
				"properties": self.properties,
				"required": list(self.required),
				"additionalProperties": False,
			},
			"annotations": {
				"title": self.title,
				"readOnlyHint": self.read_only,
				"destructiveHint": self.destructive,
				"idempotentHint": self.read_only,
				"openWorldHint": False,
			},
		}

	def run(self, arguments: dict) -> Result:
		return self.handler(**self.checked(arguments))

	def checked(self, arguments) -> dict:
		if not isinstance(arguments, dict):
			raise ToolError("Arguments must be an object.")
		if unknown := sorted(set(arguments) - set(self.properties)):
			raise ToolError(f"{self.name} takes no argument {', '.join(unknown)}.")
		if missing := [name for name in self.required if arguments.get(name) in (None, "")]:
			raise ToolError(f"{self.name} needs {', '.join(missing)}.")
		for name, value in arguments.items():
			if value is not None:
				check_value(name, value, self.properties[name])
		return {name: value for name, value in arguments.items() if value is not None}


def check_value(name: str, value, schema: dict) -> None:
	expected = TYPES.get(schema.get("type"))
	# bool is an int in Python: a true where a number belongs is still wrong
	if expected and (not isinstance(value, expected) or (expected is int and isinstance(value, bool))):
		raise ToolError(f"{name} must be a {schema['type']}.")
	if (allowed := schema.get("enum")) and value not in allowed:
		raise ToolError(f"{name} must be one of {', '.join(allowed)}.")


def page_for(ref: str, ptype: str = "read") -> str:
	"""The Builder Page `ref` names (its id, route, title or a URL of this site), if the user may `ptype` it."""
	page_id, why = resolve_page_reference(ref)
	if not page_id:
		raise ToolError(f"{why}. list_pages shows this site's pages.")
	if not frappe.has_permission("Builder Page", ptype, doc=page_id):
		raise ToolError(f"You don't have permission to {ptype} this page.")
	return page_id


def page_label(page_id: str) -> str:
	title, route, published = frappe.db.get_value(
		"Builder Page", page_id, ["page_title", "route", "published"]
	)
	state = "live" if published else "not published"
	return f"{page_id} '{title or page_id}' (/{(route or '').strip('/')}, {state})"
