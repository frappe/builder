"""Builder's MCP server: an agent such as Claude works on a site's pages with Bob's tools. The agent runs on
its user's own account. The site runs the tools and calls no model.

- tools: which of Bob's tools an agent gets, and the context each call runs in.
- server: the endpoint at /api/method/builder.api.mcp, with protocol for the MCP revisions it speaks.
- hosts: where the tools run."""
