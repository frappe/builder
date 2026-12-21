"""Bob's tools for an agent that runs somewhere else, such as Claude through an MCP connector. Start here.

A host, such as an MCP server, calls three functions as the signed-in user:

	definitions()      the tools, in MCP's shape (catalog.py)
	run(name, args)    one call (call.py)
	apply(name, args)  the change the user approved after run asked first (call.py)

The agent does the thinking on its own account: nothing here calls a model. One
run("edit_page", {"page": "home", "ops": '@a1b2 "Hi"', "version": "3f9a"}) goes like this:

1. catalog.py finds the tool: Bob's own edit_page, which works on a page.
2. call.py checks the arguments against the tool's input schema, finds the page "home" and checks the user's
   write permission on it.
3. context.py builds the ToolContext that a chat turn gives Bob's handlers, and takes the page lock.
4. call.py refuses the edit if the page changed since version 3f9a, and replies with the page as it is now.
5. Bob's handler edits the page. call.py ends its reply with the page's new version, and gives it as "structured"
   too.

The request commits when it ends. Then context.py frees the lock and keeps the page's style sets for the
agent's next call. pages.py and screen.py hold the tools that Bob has no counterpart for."""

from builder.mcp.tools import call
from builder.mcp.tools.catalog import get_offered_tools
from builder.mcp.tools.instructions import INSTRUCTIONS

__all__ = ["INSTRUCTIONS", "apply", "definitions", "run"]


def definitions(asks_user: bool = False) -> list[dict]:
	"""Bob asks the user on a card before a tool that changes the whole site runs. Only a host that can ask the
	user itself (asks_user) gets those tools."""
	return [tool.definition for tool in get_offered_tools(asks_user).values()]


def run(name: str, arguments: dict, asks_user: bool = False) -> dict:
	"""{"text", "images"}, or {"error"} for a refusal the agent can act on. A tool whose definition has an
	outputSchema also gives "structured", for MCP's structuredContent. A tool that asks first changes nothing and
	gives {"confirm", "args"}: the host asks the user, and on yes calls apply with those args."""
	return call.run(get_offered_tools(asks_user)[name], arguments)


def apply(name: str, args: dict) -> dict:
	"""Make the change the user approved: `args` as the proposal of tool `name` gave them, as Bob's Apply does."""
	return call.apply(name, args)
