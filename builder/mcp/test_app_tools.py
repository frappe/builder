"""The tools and guides of the site's other apps over MCP (builder.mcp.tools), which Bob gets in every turn."""

from unittest.mock import patch

from frappe.tests import IntegrationTestCase

from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.pending import PendingAction
from builder.ai.agent.registry import Tool
from builder.ai.test_page_changes import heading, make_page
from builder.mcp import tools

CLEARED = []


def notes_tool(name: str, side: str = "server", **fields) -> Tool:
	return Tool(name, side, f"The notes app's {name}.", {"type": "object", "properties": {}}, **fields)


class NotesWorkspace(PageWorkspace):
	@classmethod
	def get_tools(cls) -> list[Tool]:
		return [
			notes_tool(
				"notes_pin", handler=lambda ctx, args: f"Pinned on {ctx.workspace.page_id}", on_page=True
			),
			notes_tool("notes_list", handler=lambda ctx, args: "2 notes", reads_only=True),
			# waits for the user in the chat
			notes_tool("notes_ask", "terminal", handler=lambda ctx, args: "Asked"),
			notes_tool(
				"notes_clear",
				"terminal",
				handler=lambda ctx, args: CLEARED.append(args) or "Cleared",
				needs_approval=lambda ctx, args: PendingAction("Clear every note?", {"all": 1}),
			),
		]

	@classmethod
	def get_guide(cls, page_id: str | None) -> str:
		return f"Notes guide for {page_id or 'the site'}."


class TestAppTools(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		CLEARED.clear()
		for target in ("builder.mcp.tools.catalog", "builder.ai.agent.workspace"):
			self.enterContext(patch(f"{target}.get_installed_workspaces", return_value=[NotesWorkspace]))

	def test_an_apps_tools_that_run_on_the_site_come_after_builders(self):
		names = [listed["name"] for listed in tools.definitions()]
		self.assertEqual(names[-1], "notes_list")
		self.assertNotIn("notes_ask", names)
		self.assertNotIn("notes_clear", names)
		self.assertEqual(tools.run("notes_list", {})["text"], "2 notes")

	def test_a_host_that_asks_the_user_gets_an_apps_tools_that_ask_first(self):
		names = [listed["name"] for listed in tools.definitions(asks_user=True)]
		self.assertEqual(names[-2:], ["notes_list", "notes_clear"])
		proposal = tools.run("notes_clear", {}, asks_user=True)
		self.assertEqual(proposal, {"confirm": "Clear every note?", "args": {"all": 1}})
		self.assertEqual(CLEARED, [])
		self.assertEqual(tools.apply("notes_clear", proposal["args"])["text"], "Cleared")
		self.assertEqual(CLEARED, [{"all": 1}])

	def test_an_apps_tool_that_works_on_a_page_names_its_page(self):
		listed = {listed["name"]: listed for listed in tools.definitions()}
		self.assertEqual(listed["notes_pin"]["inputSchema"]["required"], ["page"])
		page_id = make_page("Pinned", "mcp-notes-pin", [heading("mcpnotes02", "Hello")])
		self.assertIn(
			f"Pinned on {page_id}\n\nPage version: ", tools.run("notes_pin", {"page": page_id})["text"]
		)

	def test_the_apps_guides_come_with_read_guide_and_with_a_page_read(self):
		self.assertIn("Notes guide for the site.", tools.run("read_guide", {"name": "apps"})["text"])
		page_id = make_page("Notes", "mcp-notes-page", [heading("mcpnotes01", "Hello")])
		read = tools.run("read_page", {"page": page_id})["text"]
		self.assertIn(f"Notes guide for {page_id}.\n\nPage version: ", read)
		edited = tools.run("edit_page", {"page": page_id, "ops": '@b1 "Hi"', "version": read.split()[-1]})
		self.assertNotIn("Notes guide", edited.get("text", edited.get("error")))
