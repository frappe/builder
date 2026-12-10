"""The Frappe Builder connector: an MCP server through which an agent such as Claude (claude.ai, Claude Desktop,
Claude Code, any MCP client) reads, builds, previews and publishes a site's Builder pages. The agent runs on its
user's own account; the site runs the tools and calls no model.

- tools: the page tools (list, read, edit, write, create, preview, publish) and the guides they follow, built on
  the code Bob's turns use.
- server: the endpoint, POST only, JSON replies, MCP 2025-03-26 to the newest revision.
- hosts: where the tools run: this site (LocalHost), or a hosting app's many sites behind one endpoint.

Any Frappe site with Builder: https://<site>/api/method/builder.api.mcp, signed in with Frappe's OAuth (on Frappe
16 and later an MCP client finds it by itself) or an API key in the Authorization header. frappe.page mounts the
same server at frappe.page/mcp for all of a member's sites (frappe_page.control.connector)."""
