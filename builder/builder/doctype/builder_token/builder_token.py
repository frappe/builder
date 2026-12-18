# Copyright (c) 2025, Frappe Technologies Pvt Ltd and contributors
# For license information, please see license.txt

import os
import uuid

import frappe
from frappe.model.document import Document
from frappe.modules.export_file import delete_folder, export_to_files
from frappe.utils.caching import redis_cache
from frappe.website.utils import clear_website_cache, delete_page_cache

from builder.export_import_standard_page import StandardFileSync
from builder.utils import is_bulk_import


class BuilderToken(StandardFileSync, Document):
	export_subdir = "variables"
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		copy_of: DF.Link | None
		dark_value: DF.Data | None
		group: DF.Data | None
		is_standard: DF.Check
		type: DF.Literal["Color", "Dimension", "Font"]
		value: DF.Data
		token_name: DF.Data
	# end: auto-generated types

	def autoname(self):
		if not self.name:
			self.name = str(uuid.uuid4())

	def after_insert(self):
		clear_builder_token_cache()

	def on_update(self):
		clear_builder_token_cache()
		self.clear_pages_for_font()
		if self.is_standard and frappe.conf.developer_mode:
			export_to_files(
				record_list=[["Builder Token", self.name, "builder_token"]], record_module="builder"
			)

		if self.has_value_changed("is_standard") and not self.is_standard:
			delete_folder("builder", "builder_token", self.name)

		self.export_standard_files()

	def on_trash(self):
		clear_builder_token_cache()
		self.clear_pages_for_font()
		if self.is_standard:
			delete_folder("builder", "builder_token", self.name)
		self.delete_standard_exported_files()

	def clear_pages_for_font(self) -> None:
		# a rendered page links the Google Fonts its Font tokens resolve to, so a cached page
		# would keep loading the old family while tokens.css already names the new one
		if self.type == "Font":
			clear_website_cache()

	def export_standard_files(self) -> None:
		if not frappe.conf.developer_mode or is_bulk_import():
			return
		from builder.export_import_standard_page import export_variables

		for app in self.referencing_apps:
			export_variables([self.name], os.path.join(frappe.get_app_path(app), "builder_files"))

	def get_referencing_pages(self, filters: dict | None = None, fields: list[str] | None = None):
		filters = filters or {}
		fields = fields or ["name"]

		pages = frappe.get_all(
			"Builder Page",
			filters=filters,
			fields=fields,
			or_filters={
				"blocks": ["like", f"%var(--{self.name})%"],
				"draft_blocks": ["like", f"%var(--{self.name})%"],
			},
		)
		return pages


@redis_cache(ttl=10 * 24 * 3600)
def get_css_variables():
	builder_tokens = frappe.get_all("Builder Token", fields=["name", "value", "dark_value"])
	css_variables = {}
	dark_mode_css_variables = {}

	for builder_token in builder_tokens:
		if not builder_token.value:
			continue
		key = f"--{builder_token.name}"
		css_variables[key] = builder_token.value
		if builder_token.dark_value:
			dark_mode_css_variables[key] = builder_token.dark_value

	return css_variables, dark_mode_css_variables


def get_token_css_value(value: str, dark_value: str | None) -> str:
	if dark_value and dark_value != value:
		return f"light-dark({value}, {dark_value})"
	return value


def get_variables_css() -> str:
	"""Render the CSS variables as an inline `:root {...}` rule.

	The /builder_assets/tokens.css route is a dynamically rendered page, not a
	real file, so the preview/PDF generator can't fetch it (it blocks access to
	non-existent local paths). Preview rendering inlines this string instead of
	linking the route. Mirrors www/builder_assets/tokens.css."""
	css_variables, dark_mode_css_variables = get_css_variables()
	if not css_variables:
		return ""

	declarations = [
		f"{key}: {get_token_css_value(value, (dark_mode_css_variables or {}).get(key))};"
		for key, value in css_variables.items()
	]

	return ":root {\n" + "\n".join(declarations) + "\n}"


def clear_builder_token_cache(doc=None, method=None):
	get_css_variables.clear_cache()
	# bust the rendered page cache for tokens.css and its compat alias variables.css
	delete_page_cache("builder_assets/tokens.css")
	delete_page_cache("builder_assets/variables.css")
