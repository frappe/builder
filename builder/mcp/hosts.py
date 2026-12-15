"""Where an endpoint's tools run. Builder's own endpoint, builder.api.mcp, serves LocalHost. A hosting app
may pass server.handle a host of its own, with the same members."""

import frappe

from builder.mcp import tools
from builder.mcp.protocol import INVALID_REQUEST, McpError


class LocalHost:
	"""This site's own pages, as the signed-in user."""

	def __init__(self):
		self.name = frappe.local.site

	def check_access(self) -> None:
		# what a chat with Bob asks for (builder.ai.api.run), since these are Bob's tools
		if not frappe.has_permission("Builder Page", "write"):
			raise McpError(INVALID_REQUEST, "This account can't edit Builder pages on this site", status=403)

	def instructions(self) -> str:
		return f"This is the Frappe Builder site {frappe.utils.get_url()}.\n\n{tools.INSTRUCTIONS}"

	def definitions(self) -> list[dict]:
		return tools.definitions()

	def run(self, name: str, arguments: dict) -> dict:
		return tools.run(name, arguments)
