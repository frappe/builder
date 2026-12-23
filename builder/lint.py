"""The frappe-builder skill's checks (skills/frappe-builder/scripts) on this site's pages and components, for agents
without a shell, such as an MCP client, to run before they publish. One source of rules: the skill's own files."""

import functools
import importlib.util
from pathlib import Path
from types import ModuleType

import frappe
from frappe.modules.utils import get_app_source_path


@frappe.whitelist(methods=["GET"])
def lint_page(page: str) -> dict:
	"""The page's draft tree (its live tree when the draft is empty), head and body HTML and linked CSS."""
	doc = frappe.get_doc("Builder Page", page)
	doc.check_permission("read")
	return SiteLint().page(doc)


@frappe.whitelist(methods=["GET"])
def lint_component(component: str) -> dict:
	"""The component's definition and data script."""
	doc = frappe.get_doc("Builder Component", component)
	doc.check_permission("read")
	return SiteLint().component(doc)


class SiteLint:
	"""Runs the skill's linter with what the site holds: its tokens, its components and their definitions."""

	def __init__(self):
		self.tokens = {
			row.name: row.value or "" for row in frappe.get_all("Builder Token", fields=["name", "value"])
		}
		self.components = set(frappe.get_all("Builder Component", pluck="name"))

	def page(self, doc) -> dict:
		roots = tree(doc.draft_blocks) or tree(doc.blocks)
		linter = skill_module("lint").Linter(
			roots, self.tokens, self.components, "page", self.definitions(roots)
		)
		code = skill_module("page_code").PageCode(doc.head_html, doc.body_html, linked_styles(doc))
		return report(linter.run() + code.run())

	def component(self, doc) -> dict:
		roots = tree(doc.block)
		linter = skill_module("lint").Linter(
			roots,
			self.tokens,
			self.components,
			"component",
			self.definitions(roots),
			doc.component_data_script or "",
		)
		return report(linter.run())

	def definitions(self, roots: list) -> dict[str, dict]:
		"""The definition of each component the tree embeds and the site has, for the skeleton checks."""
		Block = skill_module("lint").Block
		used = {
			block.extendedFromComponent
			for index, root in enumerate(roots)
			for block in Block(root, str(index)).walk()
			if block.extendedFromComponent and not block.referenceBlockId
		}
		return {
			name: frappe.parse_json(frappe.db.get_value("Builder Component", name, "block") or "{}")
			for name in used & self.components
		}


def tree(blocks) -> list:
	roots = frappe.parse_json(blocks or "[]") or []
	return [roots] if isinstance(roots, dict) else roots


def linked_styles(doc) -> dict[str, str]:
	names = [row.builder_script for row in doc.client_scripts or []]
	if not names:
		return {}
	rows = frappe.get_all(
		"Builder Client Script",
		filters={"name": ["in", names], "script_type": "CSS"},
		fields=["name", "script"],
	)
	return {row.name: row.script or "" for row in rows}


def report(issues: list[tuple[str, str, str]]) -> dict:
	rows = [{"level": level, "where": where, "message": message} for level, where, message in issues]
	errors = sum(row["level"] == "error" for row in rows)
	return {"errors": errors, "warnings": len(rows) - errors, "issues": rows}


@functools.cache
def skill_module(name: str) -> ModuleType:
	"""A module of the skill's scripts folder, which is not a package: the skill runs from a shell on its own too."""
	# get_app_source_path scrubs every part it joins, and the skill's folder has a hyphen
	path = Path(get_app_source_path("builder", "skills"), "frappe-builder", "scripts", f"{name}.py")
	spec = importlib.util.spec_from_file_location(f"builder_skill_{name}", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module
