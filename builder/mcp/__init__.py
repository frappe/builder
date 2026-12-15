"""Bob's tools for agents outside a chat, such as Claude over MCP. The agent runs on its user's own account. The
site runs the tools and calls no model.

A host lists tools.definitions(), in MCP's tool shape, and runs a call with tools.run(name, arguments) as the
signed-in user. tools.run returns {"text", "images"} or {"error"}. The host owns the transport, sign-in and rate
limits."""
