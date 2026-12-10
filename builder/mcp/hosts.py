"""Where an endpoint's tools run. An endpoint (builder.mcp.server) serves one host:

- LocalHost, the site itself: Builder's own endpoint on any site, /api/method/builder.api.mcp.
- A hosting app's host, when one endpoint serves many sites. frappe.page's control site serves each member's sites
  (frappe_page.control.connector): it adds list_sites, gives every page tool a `site` argument, and runs the tool
  on that site through the same tools (builder.mcp.tools.outcome).

A host is any object with the four members of Host."""

import frappe

from builder.mcp import tools
from builder.mcp.protocol import INVALID_REQUEST, McpError


class Host:
	name: str

	def check_access(self) -> None:
		"""Raise McpError when the signed-in user may not use these tools at all."""
		raise NotImplementedError

	def instructions(self) -> str:
		"""What the agent reads when it connects: where it is, and how to work."""
		raise NotImplementedError

	def definitions(self) -> list[dict]:
		"""The tools, as MCP lists them."""
		raise NotImplementedError

	def run(self, name: str, arguments: dict) -> dict:
		"""One tool's outcome: {"text", "images"}, or {"error"} the agent reads and acts on."""
		raise NotImplementedError


class LocalHost(Host):
	"""This site's own pages, as the signed-in user."""

	def __init__(self):
		self.name = frappe.local.site

	def check_access(self) -> None:
		if not frappe.has_permission("Builder Page", "read"):
			raise McpError(INVALID_REQUEST, "This account can't open Builder pages on this site", status=403)

	def instructions(self) -> str:
		where = (
			f"You are connected to the Frappe Builder site {frappe.utils.get_url()} as {frappe.session.user}."
		)
		return f"{where}\n\n{tools.instructions()}"

	def definitions(self) -> list[dict]:
		return tools.definitions()

	def run(self, name: str, arguments: dict) -> dict:
		return tools.outcome(name, arguments)
