from types import SimpleNamespace

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.agent.page.summary import describe_changes
from builder.ai.agent.registry import build_default_registry
from builder.ai.agent.tools.scripts import (
	apply_attach_page_script,
	apply_detach_page_script,
	apply_update_script,
)


def make_page():
	return frappe.get_doc({"doctype": "Builder Page", "page_title": "Attach Test", "blocks": "[]"}).insert()


def make_script():
	return frappe.get_doc(
		{"doctype": "Builder Client Script", "script_type": "CSS", "script": ".hero { opacity: 1; }"}
	).insert()


def attached_scripts(page_id: str) -> list[str]:
	return frappe.db.get_all(
		"Builder Page Client Script",
		filters={"parent": page_id, "parenttype": "Builder Page"},
		pluck="builder_script",
	)


class TestAttachPageScript(IntegrationTestCase):
	def test_attaches_an_existing_script(self):
		page, script = make_page(), make_script()
		args = {"script_name": script.name}
		out = apply_attach_page_script(
			SimpleNamespace(
				workspace=SimpleNamespace(
					page_id=page.name, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
				)
			),
			args,
		)
		self.assertIn("Attached shared CSS script", out)
		self.assertEqual(attached_scripts(page.name), [script.name])
		# The op is enriched with the content so the canvas script list can mirror it.
		self.assertEqual(args["script_type"], "CSS")
		self.assertEqual(args["script"], script.script)

	def test_attach_is_idempotent(self):
		page, script = make_page(), make_script()
		ctx = SimpleNamespace(
			workspace=SimpleNamespace(
				page_id=page.name, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
			)
		)
		apply_attach_page_script(ctx, {"script_name": script.name})
		out = apply_attach_page_script(ctx, {"script_name": script.name})
		self.assertIn("already attached", out)
		self.assertEqual(attached_scripts(page.name), [script.name])

	def test_unknown_script_fails(self):
		page = make_page()
		out = apply_attach_page_script(
			SimpleNamespace(
				workspace=SimpleNamespace(
					page_id=page.name, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
				)
			),
			{"script_name": "nope"},
		)
		self.assertTrue(out.startswith("FAILED"))
		self.assertEqual(attached_scripts(page.name), [])

	def test_no_open_page_fails(self):
		out = apply_attach_page_script(
			SimpleNamespace(workspace=SimpleNamespace(page_id=None)), {"script_name": "anything"}
		)
		self.assertTrue(out.startswith("FAILED"))


class TestUpdateScript(IntegrationTestCase):
	def test_updates_a_script_attached_to_the_page(self):
		page, script = make_page(), make_script()
		ctx = SimpleNamespace(
			workspace=SimpleNamespace(
				page_id=page.name, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
			)
		)
		apply_attach_page_script(ctx, {"script_name": script.name})

		out = apply_update_script(ctx, {"script_name": script.name, "script": ".hero { opacity: 0; }"})

		self.assertTrue(out.startswith(f"Updated script '{script.name}'."), out)
		self.assertIn("live", out)
		self.assertEqual(
			frappe.db.get_value("Builder Client Script", script.name, "script"), ".hero { opacity: 0; }"
		)

	def test_only_touches_a_script_on_the_open_page(self):
		page, script = make_page(), make_script()
		for page_id in (page.name, None):
			out = apply_update_script(
				SimpleNamespace(
					workspace=SimpleNamespace(
						page_id=page_id, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
					)
				),
				{"script_name": script.name, "script": ".a {}"},
			)

			self.assertTrue(out.startswith("FAILED"), page_id)
		self.assertEqual(frappe.db.get_value("Builder Client Script", script.name, "script"), script.script)


class TestDetachPageScript(IntegrationTestCase):
	def test_unlinks_the_script_and_keeps_the_doc(self):
		page, script = make_page(), make_script()
		ctx = SimpleNamespace(
			workspace=SimpleNamespace(
				page_id=page.name, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
			)
		)
		apply_attach_page_script(ctx, {"script_name": script.name})

		out = apply_detach_page_script(ctx, {"script_name": script.name})

		self.assertTrue(out.startswith(f"Removed script '{script.name}'"), out)
		self.assertEqual(attached_scripts(page.name), [])
		self.assertTrue(frappe.db.exists("Builder Client Script", script.name))

	def test_refuses_a_script_the_page_does_not_carry(self):
		page, script = make_page(), make_script()
		for page_id in (page.name, None):
			out = apply_detach_page_script(
				SimpleNamespace(
					workspace=SimpleNamespace(
						page_id=page_id, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
					)
				),
				{"script_name": script.name},
			)

			self.assertTrue(out.startswith("FAILED"), page_id)

	def test_reads_as_a_removal_in_the_chat(self):
		self.assertEqual(
			build_default_registry()
			.get("detach_page_script")
			.step_labels(None, {"script_name": "Hero Motion"}),
			("Removing script: Hero Motion", "Removed script: Hero Motion"),
		)
		self.assertEqual(describe_changes([{"tool_name": "detach_page_script"}]), "Removed a script")


class TestScriptLiveNote(IntegrationTestCase):
	"""A script saves straight onto the page: it is live where the page is served, and waits for a
	publish where it isn't."""

	def update(self, page) -> str:
		script = make_script()
		page.append("client_scripts", {"builder_script": script.name})
		page.save()
		ctx = SimpleNamespace(
			workspace=SimpleNamespace(
				page_id=page.name, mirror=lambda *args: None, ensure_revert_snapshot=lambda: None
			)
		)
		return apply_update_script(ctx, {"script_name": script.name, "script": ".hero { opacity: .9; }"})

	def test_a_draft_page_waits_for_its_publish(self):
		out = self.update(make_page())

		self.assertIn("goes live when the page is published", out)
		self.assertNotIn("already live", out)

	def test_a_published_page_runs_it_now(self):
		page = make_page()
		page.db_set("published", 1)

		self.assertIn("already live", self.update(page))

	def test_a_staging_page_runs_it_on_staging(self):
		page = make_page()
		page.db_set("staging", 1)

		self.assertIn("already on staging", self.update(page))
