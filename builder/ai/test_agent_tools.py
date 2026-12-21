"""The tools a hosting app lets Bob have (builder_allowed_agent_tools): frappe.page gives its own site's
editor page tools only, and a call to any other tool must be refused, not run."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.context import WithheldContext
from builder.ai.agent.loop import AgentRunner
from builder.ai.agent.page.workspace import PageWorkspace
from builder.ai.agent.registry import build_default_registry
from builder.ai.agent.tools.query import run_read_page
from builder.ai.agent.tools.skills import run_read_skill
from builder.ai.agent.tree import WorkingTree
from builder.ai.screen import ScreenContext
from builder.ai.session import page_home
from builder.ai.stock_look import LOCAL_FACES, FontDraw
from builder.builder.tests.hosting_hooks import hosting_hooks, no_say, page_tools, preview_tools


def offered(**hooks) -> set[str]:
	"""The tools a turn on a page is offered: the page workspace's, with its page tools."""
	with hosting_hooks(**hooks):
		return set(build_default_registry().names())


class TestAgentToolsHook(IntegrationTestCase):
	def test_every_tool_is_offered_without_a_hook_that_limits_them(self):
		every_tool = offered(builder_allowed_agent_tools=[])

		self.assertLessEqual({"run_python", "query_records", "set_home_page", "write_plugin"}, every_tool)
		self.assertEqual(offered(builder_allowed_agent_tools=[no_say]), every_tool)

	def test_only_the_tools_the_hooks_allow_are_offered(self):
		self.assertEqual(offered(builder_allowed_agent_tools=[page_tools]), {"read_page", "edit_page"})
		self.assertEqual(
			offered(builder_allowed_agent_tools=[no_say, page_tools, preview_tools]),
			{"read_page", "edit_page", "preview_page"},
		)

	def test_the_model_is_sent_only_the_allowed_tools(self):
		with hosting_hooks(builder_allowed_agent_tools=[page_tools]):
			registry = build_default_registry()

		self.assertEqual(
			{schema["function"]["name"] for schema in registry.schemas()}, {"read_page", "edit_page"}
		)

	def test_a_call_to_a_withheld_tool_is_refused(self):
		"""set_page_script and set_home_page are page tools, and run_python is the site's"""
		with hosting_hooks(builder_allowed_agent_tools=[page_tools]):
			runner = AgentRunner(
				"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext(page_home("page-x")))
			)

		for name in ("run_python", "set_page_script", "set_home_page"):
			op = {"tool_name": name, "args": {}}
			self.assertEqual(runner.op_kind(op), "withheld")
			self.assertTrue(runner.run_op(op).startswith("FAILED"))
		self.assertEqual(runner.op_kind({"tool_name": "read_page", "args": {}}), "server")

	def test_a_call_to_a_tool_that_does_not_exist_is_refused(self):
		"""A made-up name used to run as a client op and come back "Applied." """
		runner = AgentRunner(
			"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext(page_home("page-x")))
		)

		op = {"tool_name": "search_the_web", "args": {"q": "fonts"}}
		self.assertEqual(runner.op_kind(op), "unknown")
		self.assertEqual(
			runner.run_op(op),
			"FAILED: there is no tool named search_the_web. Use the tools you were given.",
		)
		# a block op is no tool call at all: an edit_page script compiles to them, and the tree refuses a made-up one
		self.assertEqual(runner.op_kind({"tool_name": "update_block", "args": {}}), "unknown")
		self.assertTrue(WorkingTree({}, publishes=False).apply("search_the_web", {}).startswith("FAILED"))

	def test_the_model_hears_which_tools_the_host_withheld(self):
		"""His instructions name search_images and set_page_script, and his next steps become buttons"""
		with hosting_hooks(builder_allowed_agent_tools=[page_tools]):
			runner = AgentRunner(
				"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext(page_home("page-x")))
			)

		context = WithheldContext().text(runner)
		withheld = context.splitlines()[0]

		for name in ("search_images", "set_page_script", "connect_form", "run_python"):
			self.assertIn(name, withheld)
		self.assertNotIn("read_page", withheld)
		self.assertIn("as a next step", context)
		# kept off the web, so its pages load no font from outside, whatever the turn is about
		self.assertIn(LOCAL_FACES, context)

	def test_nothing_is_said_where_no_hook_limits_the_tools(self):
		with hosting_hooks(builder_allowed_agent_tools=[no_say]):
			runner = AgentRunner(
				"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext(page_home("page-x")))
			)

		self.assertEqual(WithheldContext().text(runner), "")

	def test_a_run_kept_off_the_web_is_offered_no_font_draw(self):
		"""The draw's faces load from Google Fonts, and frappe.page's own site loads no font from outside"""

		def runner(hook):
			with hosting_hooks(builder_allowed_agent_tools=[hook]):
				return AgentRunner(
					"hi",
					model="m",
					api_key="k",
					workspace=PageWorkspace(ScreenContext(page_home("page-x"))),
					session_id="chat-a",
				)

		draw = ", ".join(FontDraw("chat-a").sample())
		self.assertIn(draw, runner(no_say).attach_skill("new-page", "For this page"))
		self.assertIn(draw, run_read_skill(runner(no_say), {"name": "new-page"}))
		self.assertNotIn(LOCAL_FACES, run_read_skill(runner(no_say), {"name": "new-page"}))

		for guide in (
			runner(page_tools).attach_skill("new-page", "For this page"),
			run_read_skill(runner(page_tools), {"name": "new-page"}),
		):
			self.assertNotIn(draw, guide)
			self.assertNotIn("Google Fonts catalogue", guide)
			self.assertNotIn("{{", guide)
			# the site's own faces stand, though the stock faces after it name Inter (InterVar on frappe.page)
			self.assertIn(f"{LOCAL_FACES} Never the faces generated pages all share", guide)
			self.assertIn("in any of their cuts: Fraunces", guide)

	def test_a_run_kept_off_the_web_never_asks_google_fonts_about_a_reference(self):
		"""read_page asks fonts.googleapis.com about each face that is no User Font. frappe.page's own site
		serves the landing's InterVar itself, as no User Font, so the warning sent Bob to Google for it"""
		face = f"Off Web Face {frappe.generate_hash(length=6)}"
		self.addCleanup(frappe.cache().delete_value, f"google_font_exists:{face}")
		page = frappe.get_doc(
			{
				"doctype": "Builder Page",
				"page_title": "Off the web reference",
				"draft_blocks": frappe.as_json(
					[{"element": "div", "baseStyles": {"fontFamily": face}, "children": []}]
				),
			}
		).insert()

		def read(hook):
			with hosting_hooks(builder_allowed_agent_tools=[hook]):
				runner = AgentRunner(
					"hi", model="m", api_key="k", workspace=PageWorkspace(ScreenContext(page_home("page-x")))
				)
			with patch("builder.ai.agent.tools.query.google_font_exists", return_value=False) as probe:
				return run_read_page(runner, {"page_id": page.name}), probe

		out, probe = read(page_tools)
		probe.assert_not_called()
		self.assertNotIn("FONT AVAILABILITY", out)

		out, probe = read(no_say)
		probe.assert_called_once_with(face)
		self.assertIn("FONT AVAILABILITY", out)
