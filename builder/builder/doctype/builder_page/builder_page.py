# Copyright (c) 2023, asdf and contributors
# For license information, please see license.txt

import copy
import hashlib
import re
from contextlib import nullcontext, suppress
from typing import Any
from urllib.parse import quote_plus, urlsplit

import bs4 as bs
import frappe
import frappe.utils
from frappe.utils import get_datetime, now, sbool, set_request
from frappe.utils.caching import redis_cache
from frappe.utils.jinja import render_template
from frappe.utils.pdf import get_host_url
from frappe.utils.telemetry import capture
from frappe.website.page_renderers.document_page import DocumentPage
from frappe.website.path_resolver import evaluate_dynamic_routes
from frappe.website.path_resolver import resolve_path as original_resolve_path
from frappe.website.utils import clear_cache
from frappe.website.website_generator import WebsiteGenerator
from werkzeug.routing import Map, Rule

from builder.builder.component_versions import (
	collect_restore_warnings,
	ensure_component_version,
	is_pin_outdated,
	resolve_component,
)
from builder.builder.doctype.builder_project_folder.builder_project_folder import is_system_activity
from builder.builder.doctype.builder_snapshot.builder_snapshot import prune_snapshots
from builder.builder.doctype.user_font.user_font import get_all_user_fonts
from builder.builder.page_version_restore import (
	PageVersionRestore,
	delete_unlinked_copies,
	delete_unused_token_copies,
	link_original_scripts,
	link_original_tokens,
)
from builder.builder.page_versions import (
	PAGE_VERSION_FIELDS,
	get_pinned_scripts,
	restore_scripts,
	save_page_version,
)
from builder.editor_demo import is_demo_page
from builder.export_import_standard_page import export_page_as_standard
from builder.html_preview_image import generate_preview
from builder.template_sync import delete_template_page_fixture, export_template_group
from builder.utils import (
	ColonRule,
	camel_case_to_kebab_case,
	can_serve_page,
	clean_data,
	compact_json,
	content_problems,
	count_blocks,
	escape_single_quotes,
	execute_script,
	get_builder_page_preview_file_paths,
	get_builder_path,
	is_bulk_import,
	is_component_used,
	is_isolated,
	is_mounted,
	merge_raw_styles_into_base_styles,
	normalize_legacy_raw_styles,
	sanitize_style_value,
	script_errors_as_messages,
	split_styles,
)

MOBILE_BREAKPOINT = 576
TABLET_BREAKPOINT = 768
DESKTOP_BREAKPOINT = 1024

# Number of "Publish" snapshots retained per page (manual snapshots are never auto-pruned)
KEEP_PUBLISH_SNAPSHOTS = 25
# A restore auto-saves the draft that it replaces, so the restore can be undone
AUTO_SNAPSHOT_TYPE = "Auto"
KEEP_AUTO_SNAPSHOTS = 25
SHARED_RESTORE_OPTIONS = ("none", "all_pages", "this_page")

# live and staging pages both render at their route (use as or_filters)
SERVED_PAGE_FILTERS = {"published": 1, "staging": 1}


class BuilderPageRenderer(DocumentPage):
	def can_render(self):
		# a lookup the schema refuses (a deploy ahead of its migrate) answers no page, so the site's own www
		# pages and the other renderers still resolve
		page = db_lookup(self.find_page)

		# a hosting app may refuse a page to this request (builder_can_serve_page)
		if not page or not can_serve_page(page, self.path):
			return False
		self.doctype = "Builder Page"
		self.docname = page
		self.validate_access()
		return True

	def find_page(self) -> str | None:
		return find_page_with_path(self.path) or self.find_dynamic_page()

	def find_dynamic_page(self) -> str | None:
		for d in get_web_pages_with_dynamic_routes():
			try:
				if evaluate_dynamic_routes([ColonRule(f"/{d.route}", endpoint=d.name)], self.path):
					return d.name
			except (ValueError, LookupError):
				continue
		return None

	def validate_access(self):
		if self.docname:
			self.doc = frappe.get_cached_doc(self.doctype, self.docname)
			if self.doc.authenticated_access and frappe.session.user == "Guest":
				raise frappe.PermissionError(frappe._("Please log in to view this page."))

	def set_canonical_url(self):
		if not self.doc:
			return
		context = getattr(self, "context", frappe._dict())
		if self.doc.is_home_page():
			context["canonical_url"] = frappe.utils.get_url()
		elif self.doc.canonical_url:
			context["canonical_url"] = render_template(self.doc.canonical_url, context)  # nosemgrep
		else:
			context["canonical_url"] = frappe.utils.get_url(self.path)
		self.context = context

	def set_missing_values(self):
		self.set_canonical_url()


class BuilderPage(WebsiteGenerator):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from builder.builder.doctype.builder_page_client_script.builder_page_client_script import (
			BuilderPageClientScript,
		)

		app: DF.Literal[None]
		authenticated_access: DF.Check
		blocks: DF.LongText | None
		body_html: DF.Code | None
		canonical_url: DF.Data | None
		client_scripts: DF.TableMultiSelect[BuilderPageClientScript]
		disable_indexing: DF.Check
		draft_blocks: DF.LongText | None
		dynamic_route: DF.Check
		favicon: DF.AttachImage | None
		head_html: DF.Code | None
		is_standard: DF.Check
		is_template: DF.Check
		language: DF.Data | None
		meta_description: DF.SmallText | None
		meta_image: DF.AttachImage | None
		page_data_script: DF.Code | None
		page_name: DF.Data | None
		page_title: DF.Data | None
		preview: DF.Data | None
		project_folder: DF.Link | None
		published: DF.Check
		published_at: DF.Datetime | None
		route: DF.Data | None
		staging: DF.Check
		template_group: DF.Data | None
	# end: auto-generated types

	def onload(self):
		self.set_onload("builder_path", get_builder_path())

	website = frappe._dict(
		template="templates/generators/webpage.html",
		condition_field="published",
		page_title_field="page_title",
	)

	def autoname(self):
		if not self.name:
			self.name = f"page-{frappe.generate_hash(length=8)}"

	def before_insert(self):
		self.process_blocks()
		self.set_preview()
		self.set_default_values()

	# the name is only final after insert: naming wipes whatever before_insert set
	def after_insert(self):
		capture("builder_page_created", "builder", properties=self.creation_event_properties())

	# every write path, not just insert: callers that hand over a block tree
	# (paste, AI writes, the API) would otherwise fail on update with
	# "Value for Blocks cannot be a list"
	def before_save(self):
		self.process_blocks()

	def process_blocks(self):
		for block_type in ["blocks", "draft_blocks"]:
			if isinstance(getattr(self, block_type), list):
				setattr(self, block_type, compact_json(getattr(self, block_type)))
		if not self.blocks:
			self.blocks = "[]"

	def set_preview(self):
		if not self.preview:
			self.preview = "/assets/builder/images/fallback.png"
		else:
			self.flags.skip_preview = True

	def set_default_values(self):
		if not self.page_title:
			self.page_title = "My Page"
		if not (self.route or "").strip():
			if not self.name:
				self.autoname()
			self.route = f"pages/{self.name}"

	def block_count(self) -> int:
		return count_blocks(self.draft_blocks or self.blocks)

	def creation_event_properties(self) -> dict:
		block_count = self.block_count()
		# template and duplicate are stamped by their api entry points; anything
		# else arriving with content (paste, REST) is an import
		return {
			"page": self.name,
			"source": self.flags.source or ("blank" if block_count <= 1 else "import"),
			"template_page": self.flags.template_page,
			"block_count": block_count,
		}

	def publish_event_properties(self, is_first_publish: bool) -> dict:
		return {
			"page": self.name,
			"is_first_publish": is_first_publish,
			"seconds_since_created": int(frappe.utils.time_diff_in_seconds(now(), self.creation)),
			"block_count": self.block_count(),
			"has_client_script": bool(self.client_scripts),
			"has_data_script": bool(self.page_data_script),
		}

	def validate(self):
		super().validate()  # WebsiteGenerator route normalization
		self.validate_route_variables()

		# pages of shipped template groups can only be edited in developer mode
		if (
			self.is_template
			and self.template_group
			and not frappe.conf.get("developer_mode")
			and not is_system_activity()
		):
			frappe.throw(
				frappe._("Template pages can only be modified in developer mode."),
				frappe.PermissionError,
			)

	def set_route(self):
		if self.route:
			# frappe trims slashes and dots but keeps whitespace, which reaches URLs as %20
			self.route = self.route.strip("/. \t\n")
		super().set_route()

	def validate_route_variables(self):
		if not self.route or not (":" in self.route or "<" in self.route):
			return
		try:
			Map([ColonRule(f"/{self.route}", endpoint=self.name)])
		except (ValueError, LookupError):
			frappe.throw(
				frappe._(
					"Route variables can only use letters, numbers and underscores, like :slug or <slug>"
				)
			)

	def on_update(self):
		# checked before db_set, which makes a new page look unchanged
		if (
			self.has_value_changed("route")
			or self.has_value_changed("published")
			or self.has_value_changed("published_at")
			or self.has_value_changed("staging")
			or self.has_value_changed("disable_indexing")
			or self.has_value_changed("blocks")
		):
			self.clear_route_cache()

		if self.has_value_changed("route"):
			if self.route and (":" in self.route or "<" in self.route):
				self.db_set("dynamic_route", 1)
			else:
				self.db_set("dynamic_route", 0)

		if self.has_value_changed("published") and not self.published and not self.is_new():
			capture("builder_page_unpublished", "builder", properties={"page": self.name})

		if self.has_value_changed("route") and (before := self.get_doc_before_save()):
			self.carry_home_page_from(before.route)

		if self.has_value_changed("published") and not self.published:
			# if this is homepage then clear homepage from builder settings
			if frappe.get_cached_value("Builder Settings", "Builder Settings", "home_page") == self.route:
				frappe.db.set_single_value("Builder Settings", "home_page", None)

		if (
			frappe.conf.developer_mode
			and self.is_template
			and self.template_group
			and not is_system_activity()
		):
			# target app is the hub on the hub site (template_target_app=builder_hub),
			# builder by default — keeps builder from importing the hub (circular)
			export_template_group(
				self.template_group, target_app=frappe.conf.get("template_target_app") or "builder"
			)

		self.export_standard_files()

		previous_app = doc_before.app if (doc_before := self.get_doc_before_save()) else None
		if previous_app and (not self.is_standard or previous_app != self.app):
			self.cleanup_standard_page_exports(previous_app)

	def clear_route_cache(self):
		get_web_pages_with_dynamic_routes.clear_cache()
		find_page_with_path.clear_cache()
		clear_cache(self.route)
		# the site's root falls back while no page serves the home page's route (get_website_user_home_page)
		frappe.cache.delete_key("home_page")

	def cleanup_standard_page_exports(self, app: str) -> None:
		"""Delete this page's exported files, and its orphaned dependencies, from the given app."""
		if not app or not frappe.conf.developer_mode:
			return
		doc_before = self.get_doc_before_save()

		from builder.export_import_standard_page import (
			delete_standard_client_script_files,
			delete_standard_component_files,
			delete_standard_font_files,
			delete_standard_page_files,
			delete_standard_variable_files,
			extract_components_from_blocks,
			extract_fonts_from_blocks,
			extract_variables_from_blocks,
		)

		def delete_standard_dependency_if_unreferenced(doctype, identifier, app, delete_files) -> None:
			"""Delete a dependency's exported files unless another standard page in the app still references it."""
			# blocks name fonts and tokens with no record; the export skips those too
			if not frappe.db.exists(doctype, identifier):
				return
			referencing_pages = frappe.get_doc(doctype, identifier).get_referencing_pages(
				filters={"is_standard": 1}, fields=["name", "app"]
			)
			referencing_apps = [page.app for page in referencing_pages if page.name != self.name]
			if app not in referencing_apps:
				delete_files(identifier, app)

		delete_standard_page_files(self.page_name, app)

		client_scripts = doc_before.client_scripts if doc_before else self.client_scripts
		blocks = frappe.parse_json(self.draft_blocks or self.blocks)

		dependencies = [
			(
				"Builder Client Script",
				[row.builder_script for row in client_scripts],
				delete_standard_client_script_files,
			),
			("Builder Component", extract_components_from_blocks(blocks), delete_standard_component_files),
			("Builder Token", extract_variables_from_blocks(blocks), delete_standard_variable_files),
			("User Font", extract_fonts_from_blocks(blocks), delete_standard_font_files),
		]

		for doctype, identifiers, delete_files in dependencies:
			for identifier in identifiers:
				delete_standard_dependency_if_unreferenced(doctype, identifier, app, delete_files)

	def on_trash(self):
		self.clear_route_cache()
		if self.is_home_page() and not self.route_shared():
			frappe.db.set_single_value("Builder Settings", "home_page", None)

		if self.is_template and self.template_group:
			if frappe.conf.developer_mode:
				delete_template_page_fixture(self, app=frappe.conf.get("template_target_app") or "builder")
			elif not is_system_activity():
				frappe.throw(
					frappe._("Template pages can only be deleted in developer mode."),
					frappe.PermissionError,
				)
		# clean up snapshots (reference_name is plain Data, so no link-guard removes them)
		frappe.db.delete(
			"Builder Snapshot", {"reference_doctype": "Builder Page", "reference_name": self.name}
		)

		if self.is_standard and self.app and frappe.conf.developer_mode:
			self.cleanup_standard_page_exports(self.app)

	def after_rename(self, old: str, new: str, merge: bool = False) -> None:
		if not (self.is_standard and self.app and frappe.conf.developer_mode):
			return
		from builder.export_import_standard_page import delete_standard_page_files

		# rename_doc skips on_update, and the exported JSON holds the old name
		delete_standard_page_files(old, self.app)
		self.export_standard_files()

	def export_standard_files(self) -> None:
		if not (frappe.conf.developer_mode and self.is_standard and self.app) or is_bulk_import():
			return
		export_page_as_standard(self.name, target_app=self.app)

	def add_comment(self, comment_type="Comment", text=None, comment_email=None, comment_by=None):
		if comment_type in ["Attachment Removed", "Attachment"]:
			return

		super().add_comment(
			comment_type=comment_type,
			text=text,
			comment_email=comment_email,
			comment_by=comment_by,
		)

	@frappe.whitelist()
	def publish(self):
		is_first_publish = not self.published and not self.published_at
		self.published = 1
		self.staging = 0
		self.published_at = now()
		self.promote_draft_blocks()
		self.save()
		self.claim_site_root()
		capture(
			"builder_page_published", "builder", properties=self.publish_event_properties(is_first_publish)
		)
		self.enqueue_preview_image()
		return self.route

	@frappe.whitelist()
	def publish_to_staging(self):
		"""Serve the page at its route like a live page, but keep it out of search engines and
		the sitemap (Frappe's sitemap lists only `published` pages). A live page moves there with
		`mark_as_staging` instead, so a stale editor can't take a page off live by publishing."""
		if self.published:
			frappe.throw(frappe._("This page is live. Mark it as staging instead."))
		self.staging = 1
		self.promote_draft_blocks()
		self.save()
		capture("builder_page_staged", "builder", properties={"page": self.name})
		self.enqueue_preview_image()
		return self.route

	@frappe.whitelist()
	def mark_as_staging(self):
		"""Move a live page to staging. Its live content stays at its route, and unpublished
		edits stay in the draft."""
		if not self.published:
			frappe.throw(frappe._("Only a live page can be marked as staging."))
		self.published = 0
		self.staging = 1
		self.save()
		capture("builder_page_staged", "builder", properties={"page": self.name})

	def promote_draft_blocks(self):
		if not self.draft_blocks:
			return
		save_page_version(self.name, "Publish")
		prune_snapshots("Builder Page", self.name, keep=KEEP_PUBLISH_SNAPSHOTS, snapshot_type="Publish")
		self.blocks = self.draft_blocks
		self.draft_blocks = None

	def enqueue_preview_image(self):
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"generate_page_preview_image",
			queue="short",
			enqueue_after_commit=True,
		)

	@frappe.whitelist()
	def unpublish(self):
		self.published = 0
		self.staging = 0
		self.save()

	@frappe.whitelist()
	def create_manual_snapshot(self, label: str | None = None):
		return save_page_version(self.name, "Manual", label)

	def get_own_snapshot(self, snapshot: str):
		snap = frappe.get_doc("Builder Snapshot", snapshot)
		if snap.reference_doctype != "Builder Page" or snap.reference_name != self.name:
			frappe.throw(frappe._("Snapshot does not belong to this page"))
		return snap

	@frappe.whitelist()
	def get_restore_plan(self, snapshot: str) -> list[dict]:
		data = frappe.parse_json(self.get_own_snapshot(snapshot).data)
		return PageVersionRestore(self.name, data).changes

	@frappe.whitelist()
	def get_version_preview(self, snapshot: str) -> str | None:
		"""The version's blocks with its token values on the root block, so a preview shows its colors."""
		data = frappe.parse_json(self.get_own_snapshot(snapshot).data)
		blocks = data.get("draft_blocks") or data.get("blocks")
		return PageVersionRestore(self.name, data).add_token_overrides(blocks) if blocks else blocks

	@frappe.whitelist()
	def restore_snapshot(self, snapshot: str, shared: str = "none", live: bool = False):
		"""Restore a version and put it where the page is: live, staging or draft only, so
		the blocks go out with the scripts and page settings, which have no draft. An AI
		revert stays in the draft: it undoes one turn of edits there, unless `live` says
		the turn's edits went out by auto-publish, so their revert goes out too.

		`shared` says what happens to the shared documents the version pins: "none" leaves
		them as they are, "all_pages" restores them for every page that uses them, and
		"this_page" gives only this page the version's tokens and scripts."""
		if shared not in SHARED_RESTORE_OPTIONS:
			frappe.throw(frappe._("Unknown restore option: {0}").format(shared))
		snap = self.get_own_snapshot(snapshot)
		if snap.snapshot_type != "AI":
			save_page_version(self.name, AUTO_SNAPSHOT_TYPE)
			prune_snapshots(
				"Builder Page", self.name, keep=KEEP_AUTO_SNAPSHOTS, snapshot_type=AUTO_SNAPSHOT_TYPE
			)
		data = frappe.parse_json(snap.data)
		# The live page runs the data script and client scripts as they are, so once an AI turn's
		# work went live (Bob's publish_page, or a Publish after the turn) the pre-turn ones would
		# strip it of what its blocks rely on: then only the draft goes back.
		live = sbool(live)
		kept_live = snap.snapshot_type == "AI" and not live and self.went_live_since(snap.creation)
		restore = PageVersionRestore(self.name, data)
		# shared documents first, so a deleted script that comes back can be linked again
		if shared == "all_pages":
			restore.restore_for_all_pages()
		elif snap.snapshot_type == "AI" and not kept_live:
			# an AI revert also undoes the turn's edits to the content of shared scripts
			restore_scripts(get_pinned_scripts(data))
		self.set_version_fields(data, blocks_only=kept_live)
		if shared == "this_page":
			restore.restore_for_this_page(self)
		blocks = self.draft_blocks
		warnings = collect_restore_warnings(blocks) + self.unlink_deleted_scripts()
		if kept_live:
			warnings.append(
				frappe._(
					"This AI edit was already published, so your live page keeps it, and the page's scripts "
					"and data script stay as they are: only the draft went back. Publish to put that live."
				)
			)
		self.save()
		if snap.snapshot_type != "AI" or live:
			self.republish()
		return {"draft_blocks": blocks, "warnings": warnings}

	def set_version_fields(self, data: dict, blocks_only: bool = False) -> None:
		# stored blocks already carry pinned component versions; key depends on capture-time state
		blocks = data.get("draft_blocks") or data.get("blocks")
		# re-compact: older snapshots may hold pretty-printed blocks
		self.draft_blocks = compact_json(frappe.parse_json(blocks)) if blocks else blocks
		if blocks_only:
			return
		for field in PAGE_VERSION_FIELDS:
			if field in data:
				self.set(field, data[field])
		if "client_scripts" in data:
			self.set(
				"client_scripts",
				[{"builder_script": s.get("builder_script")} for s in data["client_scripts"]],
			)

	def unlink_deleted_scripts(self) -> list[str]:
		names = [row.builder_script for row in self.client_scripts]
		existing = (
			set(frappe.get_all("Builder Client Script", {"name": ["in", names]}, pluck="name"))
			if names
			else set()
		)
		self.set("client_scripts", [{"builder_script": name} for name in names if name in existing])
		return [
			frappe._("Script {0} was deleted, so the page no longer uses it").format(name)
			for name in names
			if name not in existing
		]

	def republish(self):
		if self.published:
			self.publish()
		elif self.staging:
			self.publish_to_staging()

	@frappe.whitelist()
	def remove_page_overrides(self):
		"""Use the shared tokens and scripts again, in place of the copies that a page-only restore linked."""
		self.draft_blocks, token_copies = link_original_tokens(self.draft_blocks or self.blocks)
		script_copies = link_original_scripts(self)
		self.save()
		delete_unused_token_copies(token_copies)
		delete_unlinked_copies(script_copies)
		return self.draft_blocks

	def went_live_since(self, when) -> bool:
		"""Whether a publish, live or to staging, put this page's draft at its route after `when`,
		and the page is still served there."""
		if not (self.published or self.staging):
			return False
		if self.published_at and get_datetime(self.published_at) > get_datetime(when):
			return True
		filters = {"reference_doctype": self.doctype, "reference_name": self.name, "snapshot_type": "Publish"}
		return bool(frappe.db.exists("Builder Snapshot", {**filters, "creation": (">", when)}))

	@frappe.whitelist()
	def get_current_component_version(self, component_id: str):
		# mint/reuse a version of the component's current state for the editor to re-pin to
		return ensure_component_version(component_id)

	@frappe.whitelist()
	def get_outdated_component_pins(self, pins: str):
		# of the editor's pinned (component_id, version) pairs, return those whose live component changed
		pins = frappe.parse_json(pins) if isinstance(pins, str) else pins
		outdated = []
		for pin in pins or []:
			component_id, version = pin.get("component_id"), pin.get("version")
			if component_id and version and is_pin_outdated(component_id, version):
				outdated.append({"component_id": component_id, "version": version})
		return outdated

	def get_context(self, context):
		# delete default favicon
		del context.favicon
		context.disable_indexing = self.disable_indexing or self.staging

		context.preview = getattr(getattr(frappe.local, "request", None), "for_preview", None)

		if context.preview:
			context.disable_auto_dark_mode = 0
			# /builder_assets/tokens.css is a rendered route, not a real file, so
			# the preview/PDF generator can't fetch it. Inline the variables instead.
			from builder.builder.doctype.builder_token.builder_token import get_variables_css

			context.inline_tokens_css = get_variables_css()
			# Honour the dark/light mode the editor previews in (canvasDarkMode), so the
			# initial server render matches it instead of falling back to the OS scheme.
			scheme = frappe.form_dict.get("prefers_color_scheme")
			if scheme in ("dark", "light"):
				context.prefers_color_scheme = scheme
		else:
			context.disable_auto_dark_mode = frappe.get_cached_value(
				"Builder Settings", "Builder Settings", "disable_auto_dark_mode"
			)

		page_data = self._get_page_data(for_render=True)
		if page_data.get("title"):
			context.title = page_data.get("page_title")

		blocks = self.blocks

		if context.preview and self.draft_blocks:
			blocks = self.draft_blocks

		content, style, fonts, has_dual_mode_image = get_block_html(blocks)

		# Propagate the root block's background to html/body. Otherwise a full-bleed
		# (e.g. all-black) page paints only its root <div>, and everything the div
		# doesn't cover — the preview screenshot's canvas, a short page's tail,
		# overscroll — falls through to the browser's default white.
		context.page_background = get_root_background(blocks)

		if self.dynamic_route or page_data or self.page_data_script:
			context.no_cache = 1
		context.has_dual_mode_image = has_dual_mode_image

		self.set_custom_font(context, fonts)
		context.font_urls = get_google_font_urls(fonts)
		context.__content = content
		context.style = render_template(style, page_data)  # nosemgrep
		context.editor_link = f"/{get_builder_path()}/page/{self.name}"
		if frappe.form_dict and self.dynamic_route:
			query_string = "&".join(
				[
					f"{frappe.utils.escape_html(frappe.utils.quote(k))}={frappe.utils.escape_html(frappe.utils.quote(v))}"
					for k, v in frappe.form_dict.items()
				]
			)
			context.editor_link += f"?{query_string}"

		context.page_name = self.name
		if is_demo_page(self.name) and not context.preview:
			context.editor_demo_url = f"/{get_builder_path()}/demo/{self.name}"
			# the file is served immutable for a year, so a build has to change its URL
			version = frappe.utils.get_build_version()
			context.editor_demo_script = f"/assets/builder/js/editor_demo.js?v={version}"
		if context.preview:
			if self.dynamic_route and hasattr(frappe.local, "request"):
				context.base_url = frappe.utils.get_url(frappe.local.request.path or self.route)
			else:
				context.base_url = frappe.utils.get_url(self.route)

		context.update(page_data)

		self.set_style_and_script(context)
		self.set_meta_tags(context=context, page_data=page_data)
		self.set_favicon(context)
		self.set_language(context)
		# tojson can't serialize dates or decimals; frappe's encoder can
		context.page_data = frappe.parse_json(frappe.as_json(clean_data(context.page_data)))
		context["__content"] = render_template(context.__content, context)  # nosemgrep

	def set_meta_tags(self, context, page_data=None):
		if not page_data:
			page_data = {}

		# a data script's title (one record per URL) is the tab's, so it is the share title too
		title = page_data.get("title") or self.page_title
		metatags = {
			"title": title or "My Page",
			"description": self.meta_description or title,
			"image": self.meta_image or self.preview,
		}
		metatags.update(page_data.get("metatags", {}))
		context.metatags = metatags

	def set_favicon(self, context):
		if not context.get("favicon"):
			context.favicon = self.favicon
		if not context.get("favicon"):
			context.favicon = frappe.get_cached_value("Builder Settings", "Builder Settings", "favicon")

	def set_language(self, context):
		# Set page-specific language, then one set by the page data script,
		# or fall back to default language from Builder Settings
		context.language = self.language or context.get("language")
		if not context.language:
			context.default_language = (
				frappe.get_cached_value("Builder Settings", "Builder Settings", "default_language") or "en"
			)

	def is_component_used(self, component_id):
		if self.blocks and is_component_used(self.blocks, component_id):
			return True
		elif self.draft_blocks and is_component_used(self.draft_blocks, component_id):
			return True

	def set_style_and_script(self, context):
		builder_settings = frappe.get_cached_doc("Builder Settings", "Builder Settings")
		if builder_settings.script:
			context.setdefault("scripts", []).append(builder_settings.script_public_url)
		if builder_settings.style:
			context.setdefault("styles", []).append(builder_settings.style_public_url)

		client_scripts = self.get("client_scripts") or []
		for script in client_scripts:
			script_doc = frappe.get_cached_doc("Builder Client Script", script.builder_script)
			if script_doc.script_type == "JavaScript":
				context.setdefault("scripts", []).append(script_doc.public_url)
			else:
				context.setdefault("styles", []).append(script_doc.public_url)

		if not context.get("_head_html"):
			context._head_html = ""

		if not context.get("_body_html"):
			context._body_html = ""

		if builder_settings.head_html:
			context._head_html += builder_settings.head_html
		if builder_settings.body_html:
			context._body_html += builder_settings.body_html

		if self.head_html:
			context._head_html += self.head_html
		if self.body_html:
			context._body_html += self.body_html

		context["_head_html"] = render_template(context._head_html, context)  # nosemgrep
		context["_body_html"] = render_template(context._body_html, context)  # nosemgrep

	def get_app_page_data(self) -> dict:
		"""Data installed apps give this page through the builder_page_data hook, each under its app's name,
		so bindings read `<app>.<key>`. The page's own data script runs after, with this data already in `data`."""
		app_data = {}
		for app in frappe.get_installed_apps():
			for method in frappe.get_hooks("builder_page_data", app_name=app):
				if data := frappe.get_attr(method)(self):
					app_data.setdefault(app, {}).update(data)
		return app_data

	@frappe.whitelist()
	def get_page_data(self, route_variables: dict | None = None) -> dict:
		return self._get_page_data(route_variables=route_variables, for_render=False)

	def _get_page_data(self, route_variables: dict | None = None, for_render: bool = False) -> dict:
		if route_variables:
			frappe.form_dict.update({k: v for k, v in route_variables.items()})
		# the page's script sees what apps gave, so it can read or change it
		page_data = frappe._dict(self.get_app_page_data())
		if self.page_data_script:

			def redirect(location: str, http_status_code: int = 302):
				if for_render:
					frappe.local.flags.redirect_location = location
					raise frappe.Redirect(http_status_code)

			_locals = dict(data=page_data, redirect=redirect)
			# the editor's toast says why the script failed; a visitor only gets the error page
			with nullcontext() if for_render else script_errors_as_messages():
				execute_script(self.page_data_script, _locals, self.name)
			page_data.update(_locals["data"])

		# do not let users replace __content
		page_data.pop("__content", None)

		return page_data

	def generate_page_preview_image(self, html=None):
		public_path, local_path = get_builder_page_preview_file_paths(self)
		if not html:
			html = self.get_preview_html()

		# an isolated site's pages load nothing from outside, and its server fetches nothing from outside for them
		generate_preview(html, local_path, block_external=is_isolated())
		self.db_set("preview", public_path, commit=True, update_modified=False)

	def get_preview_html(self, color_scheme: str | None = None, route_variables: dict | None = None) -> str:
		"""Render this page in preview mode (uses draft_blocks when present), so a
		preview can be generated for unpublished/draft pages too — not just for
		pages reachable via their published route. `color_scheme` ("light"/"dark")
		forces that mode, and `route_variables` fill a dynamic route, as the editor's preview does.
		A page the hosting app refuses to render
		(builder_content_problems) gets a document naming the problems instead: a preview renders the
		page's Jinja on the server, wherever its content came from."""
		if problems := content_problems(self, rendering=True):
			return refused_preview_html(self.name, problems)
		# set_request() swaps frappe.local.request for a faked GET request. When
		# this runs synchronously inside a real web request (e.g. run_doc_method),
		# that clobbers the live request and drops its `after_response`, which
		# then breaks sync_database. Save and restore the original request.
		previous_request = getattr(frappe.local, "request", None)
		# The render gets its own form_dict: a scheme left behind (even as None) leaks
		# into the caller's later renders, and dynamic routes quote every value.
		previous_form_dict = frappe.local.form_dict
		# The fake request keeps the caller's host and scheme: the page's <base> is built from
		# them, and a screenshot serves this site's files only from that host (Frappe's
		# Chromium interceptor). On localhost, every /files image came out broken.
		host_url = get_host_url()
		try:
			set_request(
				method="GET",
				path=f"/{self.route or ''}",
				base_url=host_url,
				headers={"X-Forwarded-Proto": urlsplit(host_url).scheme},
			)
			frappe.local.request.for_preview = True
			frappe.local.no_cache = 1
			frappe.local.form_dict = frappe._dict({**previous_form_dict, **(route_variables or {})})
			if color_scheme:
				frappe.local.form_dict.prefers_color_scheme = color_scheme
			renderer = BuilderPageRenderer(path="")
			renderer.docname = self.name
			renderer.doctype = "Builder Page"
			renderer.init_context()
			return str(renderer.render().data, "utf-8")
		finally:
			frappe.local.request = previous_request
			frappe.local.form_dict = previous_form_dict

	def set_custom_font(self, context, font_map):
		all_user_fonts = get_all_user_fonts()
		user_fonts = [f for f in all_user_fonts if f.font_name in font_map]
		if user_fonts:
			context.custom_fonts = user_fonts
		for font in user_fonts:
			font_map.pop(font.font_name, None)

	def replace_component(self, target_component, replace_with):
		updates = {}
		if self.blocks:
			blocks = frappe.parse_json(self.blocks)
			self.blocks = compact_json(replace_component_in_blocks(blocks, target_component, replace_with))
			updates["blocks"] = self.blocks
		if self.draft_blocks:
			draft_blocks = frappe.parse_json(self.draft_blocks)
			self.draft_blocks = compact_json(
				replace_component_in_blocks(draft_blocks, target_component, replace_with)
			)
			updates["draft_blocks"] = self.draft_blocks

		# one db_set (single commit per page) instead of one commit per field
		if updates:
			self.db_set(updates, commit=True, update_modified=False)

		self.clear_route_cache()

	def is_home_page(self):
		"""Check if this page is set as the home page in Builder Settings."""
		return frappe.get_cached_value("Builder Settings", "Builder Settings", "home_page") == self.route

	def route_shared(self, route: str | None = None) -> bool:
		"""Whether another page has this route (a live page and its staging copy share one)."""
		return bool(
			frappe.db.exists("Builder Page", {"route": route or self.route, "name": ("!=", self.name)})
		)

	def carry_home_page_from(self, old_route: str | None):
		"""The home page stays the home page under its new route, so the site's root doesn't lose it."""
		home_page = frappe.get_cached_value("Builder Settings", "Builder Settings", "home_page")
		if not old_route or home_page != old_route or self.route_shared(old_route):
			return
		dynamic = ":" in self.route or "<" in self.route
		frappe.db.set_single_value("Builder Settings", "home_page", None if dynamic else self.route)

	def claim_site_root(self):
		"""Make this live page the site's home page when it is the site's only live page and nothing answers the
		site's root yet, so visitors at the site's address see it instead of a login page."""
		from builder.builder.doctype.builder_settings.builder_settings import site_has_home_page

		if self.is_template or self.authenticated_access or not self.route:
			return
		if ":" in self.route or "<" in self.route:
			return
		if frappe.db.exists("Builder Page", {"published": 1, "is_template": 0, "name": ("!=", self.name)}):
			return
		if site_has_home_page():
			return
		settings = frappe.get_single("Builder Settings")
		settings.home_page = self.route
		settings.save(ignore_permissions=True)


def replace_component_in_blocks(blocks, target_component, replace_with) -> list[dict]:
	for target_block in blocks:
		if target_block.get("extendedFromComponent") == target_component:
			new_component_block = frappe.parse_json(
				frappe.get_cached_value("Builder Component", replace_with, "block")
			)
			target_block.clear()
			target_block.update(new_component_block)
			target_block["extendedFromComponent"] = replace_with
			reset_with_component(target_block, replace_with, new_component_block.get("children"))
		else:
			target_block["children"] = replace_component_in_blocks(
				target_block.get("children", []) or [], target_component, replace_with
			)

	return blocks


@frappe.whitelist()
def get_block_data(
	block_id: str,
	block_data_script: str,
	props: str,
	prev_block_data: dict | None = None,
	route_variables: dict | None = None,
):
	if route_variables:
		frappe.form_dict.update({k: v for k, v in route_variables.items()})
	frappe.has_permission("Builder Page", "write", throw=True)
	props = frappe.parse_json(props or "{}")
	block_data = frappe._dict()
	_locals = dict(block=frappe._dict(prev_block_data or {}), props=props)
	execute_script(block_data_script, _locals, block_id)

	if isinstance(_locals["block"], dict):
		block_data = frappe._dict({k: v for k, v in _locals["block"].items() if prev_block_data.get(k) != v})
	return block_data


def get_root_background(blocks: str | list) -> str | None:
	"""The page's root (body) block background, to paint html/body so a full-bleed
	page has no white gaps. Returns a CSS value (color, var(--token), or gradient)
	or None when the root sets no background. `background`/`backgroundImage` (a
	gradient) win over a plain `backgroundColor`."""
	data = blocks if isinstance(blocks, list) else frappe.parse_json(blocks or "[]")
	root = (data[0] if data else None) if isinstance(data, list) else data
	if not isinstance(root, dict):
		return None
	styles = root.get("baseStyles") or {}
	return styles.get("background") or styles.get("backgroundImage") or styles.get("backgroundColor") or None


def get_block_html(blocks: str | list) -> tuple[str, str, dict, bool]:
	"""
	Main entry point for converting blocks to HTML.

	#### Args:
		blocks: JSON string or list of block dictionaries

	#### Returns:
		Tuple of (`html_content`, `css_styles`, `font_map`, `has_dual_mode_image`)
	"""
	blocks = frappe.parse_json(blocks)
	if not isinstance(blocks, list):
		blocks = [blocks]
	normalize_legacy_raw_styles(blocks)

	soup = bs.BeautifulSoup("", "html.parser")
	style_tag = soup.new_tag("style")
	font_map = {}

	# Shared state during rendering
	shared_state = {
		"soup": soup,
		"style_tag": style_tag,
		"font_map": font_map,
		"has_dual_mode_image": False,
		"standard_props_stack": {},  # prop_name -> list of prop_info
		"global_script_tag": soup.new_tag("script"),
		"used_block_scripts": set(),
	}

	html_parts = []

	for block in blocks:
		block, component_id = extend_block_with_component(block)
		props = process_block_props(block, None, shared_state["standard_props_stack"])
		block_context = get_block_context(block, props, component_id)

		tag = build_tag(block, shared_state)
		# Add global script to the top
		tag.insert(0, shared_state["global_script_tag"])

		html = wrap_html_with_context(str(tag), block_context)

		cleanup_props_stack(props, shared_state["standard_props_stack"])

		html_parts.append(html)

	return (
		"".join(html_parts),
		str(style_tag),
		font_map,
		shared_state["has_dual_mode_image"],
	)


def build_tag(
	block: dict,
	state: dict,
	data_key: dict | None = None,
	ancestor_font: str | None = None,
	ancestor_italic: bool = False,
) -> bs.Tag:
	"""
	Transforms a single block to an HTML tag.

	#### Returns:
		BeautifulSoup tag element
	"""

	set_dynamic_content_placeholders(block, data_key)

	all_styles = [
		block.get("baseStyles") or {},
		block.get("mobileStyles") or {},
		block.get("tabletStyles") or {},
	]
	resolved_font = (
		next(
			(s.get("fontFamily", "").strip("'\"") for s in all_styles if s.get("fontFamily")),
			None,
		)
		or ancestor_font
	)
	# font-style cascades exactly like font-family: the block's own value wins,
	# otherwise italic (or not) is inherited from the ancestor
	resolved_italic = next(
		(str(s["fontStyle"]).lower() in ("italic", "oblique") for s in all_styles if s.get("fontStyle")),
		ancestor_italic,
	)

	tag = create_html_tag(block, state, ancestor_font=resolved_font)

	if resolved_italic and resolved_font:
		weight = next((s.get("fontWeight") for s in all_styles if s.get("fontWeight")), 400)
		register_italic_font(state["font_map"], get_font_family(resolved_font), weight)

	if is_repeater_block(block):
		render_repeater_children(
			tag, block, data_key, state, ancestor_font=resolved_font, ancestor_italic=resolved_italic
		)
	else:
		render_children(
			tag, block, data_key, state, ancestor_font=resolved_font, ancestor_italic=resolved_italic
		)

	attach_client_script(tag, block, state)

	# Add body scripts for body element
	effective_element = block.get("originalElement") or block.get("element")
	if effective_element == "body":
		tag.append("{% include 'templates/generators/webpage_scripts.html' %}")

	return tag


def get_block_context(block: dict, props: dict, component_id: str | None) -> dict:
	"""
	Get the Jinja template context for a block.

	#### Returns:
		Dict with keys: { `all_props`, `passed_down_props` }
	"""
	all_props = {name: info["value"] for name, info in props.items()}
	passed_down_props = {name: info["value"] for name, info in props.items() if info["is_passed_down"]}

	return {
		"block_id": block.get("blockId"),
		"component_id": component_id,
		"all_props": all_props,
		"passed_down_props": passed_down_props,
	}


def cleanup_props_stack(props: dict, props_stack: dict):
	"""Remove standard props from the stack after processing."""
	for name, info in props.items():
		if info["is_standard"] and name in props_stack:
			props_stack[name].pop()


def process_block_props(block: dict, data_key: dict | None, props_stack: dict) -> dict:
	"""
	Process all properties of a block. Also adds standard props info to the props stack if applicable.

	#### Returns:
		Dict with keys: { `value`, `is_standard`, `is_passed_down` }
	"""
	props = {}

	for prop_name, prop_config in block.get("props", {}).items():
		is_standard = prop_config.get("isStandard", False)
		is_passed_down = prop_config.get("isPassedDown", False)

		value = interpret_prop_value(prop_config, data_key)

		# Track standard properties in stack
		if is_standard:
			props_stack.setdefault(prop_name, []).append(prop_config)

		props[prop_name] = {"value": value, "is_standard": is_standard, "is_passed_down": is_passed_down}

	return props


def interpret_prop_value(prop_config: dict, data_key: dict | None) -> Any:
	"""Interpret prop value based on its configuration (static or dynamic)."""
	is_dynamic = prop_config.get("isDynamic", False)
	is_standard = prop_config.get("isStandard", False)
	comes_from = prop_config.get("comesFrom", "props")
	value = prop_config.get("value")
	is_empty = value is None or value == ""

	default_value = None
	if is_standard:
		prop_type = prop_config.get("propOptions", {}).get("type")
		default_value = parse_static_value(
			prop_config.get("propOptions", {}).get("options", {}).get("defaultValue"), prop_type
		)

	if is_empty:
		return default_value if is_standard else "undefined"

	if is_dynamic:
		return get_dynamic_props_template(value, comes_from, data_key, default_value)

	if is_standard:
		prop_type = prop_config.get("propOptions", {}).get("type")
		value = parse_static_value(value, prop_type)

	return value if not is_empty else "undefined"


def get_binding_key(key: str, comes_from: str, data_key: dict | None, missing: str = "{}") -> str:
	"""Jinja expression for a bound key that survives a missing root."""
	if comes_from == "props":
		return jinja_safe_key(f"props.{key}", missing)
	if comes_from == "componentData":
		return jinja_safe_key(f"component.{key}", missing)
	if data_key:
		return jinja_safe_key(f"{extract_data_key(data_key)}.{key}", missing)
	# a flat key keeps 0 and "" as-is; only a dotted path raises when its root is undefined
	if is_safe_data_key(key) and "." not in key:
		return key
	return jinja_safe_key(key, missing)


def get_dynamic_props_template(
	prop_value: str, comes_from: str, data_key: dict | None, default_value: Any
) -> str:
	"""Get a Jinja template reference for dynamic properties."""
	# props tell a missing path apart from an empty object, so the chain ends in none
	key = get_binding_key(prop_value, comes_from, data_key, missing="none")
	# a number, boolean or object default is a literal of its own type, not a quoted string
	fallback = to_jinja_literal(default_value) if default_value is not None else "'undefined'"
	return f"{{{{ {key} if {key} is defined and {key} is not none else {fallback} }}}}"


# Reserved characters and existing %-escapes pass through, so absolute and data: URLs
# survive; only what a URL can't carry literally (spaces, non-ASCII) is encoded.
URL_SAFE_CHARS = "/:?#[]@!$&'()*+,;=%"


def quote_url(url: str | None) -> str | None:
	if not url:
		return None
	# In a data: URL "#" is payload (fill='#fff'), not a fragment.
	safe = URL_SAFE_CHARS.replace("#", "") if url.startswith("data:") else URL_SAFE_CHARS
	return frappe.utils.quote(url, safe=safe)


def create_html_tag(block: dict, state: dict, ancestor_font: str | None = None) -> bs.Tag:
	"""Create HTML tag element with attributes, classes, and styling."""
	soup = state["soup"]

	element = block.get("originalElement") or block.get("element") or "div"

	# fix: since p inside p is illegal
	if element in ["p", "__raw_html__"]:
		element = "div"

	if element == "img":
		attributes = block.get("attributes", {})
		dark_src = quote_url(attributes.get("darkSrc"))
		light_src = quote_url(attributes.get("src"))
		if dark_src and light_src:
			picture_tag = soup.new_tag("picture")

			# Add source for dark mode
			dark_source = soup.new_tag("source")
			dark_source["srcset"] = dark_src
			dark_source["media"] = "(prefers-color-scheme: dark)"
			dark_source["data-scheme"] = "dark"  # used by manual theme toggle script
			# browsers don't hide <source>, and display: contents on picture turns it into a flex/grid item
			dark_source["style"] = "display: none;"
			picture_tag.append(dark_source)
			picture_tag.attrs["style"] = "display: contents;"
			state["has_dual_mode_image"] = True

			tag = soup.new_tag("img")
			tag.attrs = {k: v for k, v in attributes.items() if k != "darkSrc"}
		else:
			if dark_src:  # use as src if no light src
				attributes["src"] = dark_src
				del attributes["darkSrc"]
			tag = soup.new_tag(element)
			tag.attrs = attributes.copy()
			picture_tag = None
	else:
		tag = soup.new_tag(element)
		tag.attrs = block.get("attributes", {})
		picture_tag = None

	for key, value in block.get("customAttributes", {}).items():
		tag[key] = value

	# Stamp the live blockId so duplicated blocks each get their own tracking id.
	if tag.get("data-track") and block.get("blockId"):
		tag["data-track"] = block.get("blockId")

	classes = build_tag_classes(block, state, ancestor_font=ancestor_font)
	tag.attrs["class"] = " ".join(classes)

	add_inner_html_content(tag, block, state, ancestor_font=ancestor_font)

	if picture_tag is not None:
		picture_tag.append(tag)
		return picture_tag

	return tag


def build_tag_classes(block: dict, state: dict, ancestor_font: str | None = None) -> list[str]:
	"""Build list of CSS classes for the tag."""
	classes = block.get("classes", [])
	if isinstance(classes, str):
		classes = [c.strip() for c in classes.split(",") if c.strip()]
	else:
		classes = classes.copy()
	element = block.get("originalElement") or block.get("element")

	text_elements = {"span", "h1", "p", "b", "h2", "h3", "h4", "h5", "h6", "label", "a"}
	if element in text_elements:
		classes.insert(0, "__text_block__")

	if block.get("baseStyles") or block.get("tabletStyles") or block.get("mobileStyles"):
		style_class = generate_and_apply_styles(block, state, ancestor_font=ancestor_font)
		classes.insert(0, style_class)

	return classes


def generate_and_apply_styles(block: dict, state: dict, ancestor_font: str | None = None) -> str:
	"""Generate a unique style class and append all styles to the style tag."""
	style_class = f"fb-{frappe.generate_hash(length=8)}"
	style_tag = state["style_tag"]
	font_map = state["font_map"]

	styles = {
		"base": split_styles(block.get("baseStyles", {})),
		"mobile": split_styles(block.get("mobileStyles", {})),
		"tablet": split_styles(block.get("tabletStyles", {})),
	}

	style_list = [
		styles["base"]["regular"],
		styles["mobile"]["regular"],
		styles["tablet"]["regular"],
	]
	set_fonts(style_list, font_map, inherited_font=ancestor_font)

	# Append styles for different states and devices
	# Base
	append_style(styles["base"]["regular"], style_tag, style_class)
	append_state_style(styles["base"]["state"], style_tag, style_class)

	# Tablet
	append_style(styles["tablet"]["regular"], style_tag, style_class, device="tablet")
	append_state_style(styles["tablet"]["state"], style_tag, style_class, device="tablet")

	# Mobile
	append_style(styles["mobile"]["regular"], style_tag, style_class, device="mobile")
	append_state_style(styles["mobile"]["state"], style_tag, style_class, device="mobile")

	return style_class


def add_inner_html_content(tag: bs.Tag, block: dict, state: dict, ancestor_font: str | None = None):
	"""Add inner HTML content to the tag."""
	inner_content = block.get("innerHTML")
	if inner_content:
		# Ensure inner_content is a string before passing to BeautifulSoup
		if not isinstance(inner_content, (str, bytes)):
			inner_content = str(inner_content)
		inner_soup = bs.BeautifulSoup(inner_content, "html.parser")
		set_fonts_from_html(inner_soup, state["font_map"])
		set_italics_from_html(inner_soup, state["font_map"], ancestor_font)
		if inner_soup.contents:
			tag.append(inner_soup)


def set_italics_from_html(soup, font_map, ancestor_font: str | None = None):
	"""Register italics used inside a block's inner HTML: <i>/<em> tags or
	inline font-style spans, which inherit the block's resolved font."""
	fallback = get_font_family(ancestor_font) if ancestor_font else None
	if soup.find(["i", "em"]):
		register_italic_font(font_map, fallback)
	for tag in soup.find_all(style=True):
		style = tag.attrs.get("style", "")
		if not re.search(r"font-style\s*:\s*(italic|oblique)", style):
			continue
		family = None
		for declaration in style.split(";"):
			if "font-family" in declaration:
				family = get_font_family(declaration.split(":", 1)[1])
		register_italic_font(font_map, family or fallback)


def is_repeater_block(block: dict) -> bool:
	"""Check if block is a repeater (loop) block."""
	return bool(
		block.get("isRepeaterBlock") and block.get("children") and (block.get("dataKey") or {}).get("key")
	)


def render_children(
	tag: bs.Tag,
	block: dict,
	data_key: dict | None,
	state: dict,
	ancestor_font: str | None = None,
	ancestor_italic: bool = False,
):
	"""Render (non-repeater) children."""
	for child in block.get("children", []) or []:
		child, component_id = extend_block_with_component(child)
		child_props = process_block_props(child, data_key, state["standard_props_stack"])
		child_context = get_block_context(child, child_props, component_id)
		child_context["visibility_key"] = get_visibility_condition_key(child, data_key)

		child_tag = build_tag(
			child, state, data_key, ancestor_font=ancestor_font, ancestor_italic=ancestor_italic
		)

		append_child_with_context(tag, child_tag, child_context)
		cleanup_props_stack(child_props, state["standard_props_stack"])


def render_repeater_children(
	tag: bs.Tag,
	block: dict,
	data_key: dict | None,
	state: dict,
	ancestor_font: str | None = None,
	ancestor_italic: bool = False,
):
	"""Render children for repeater blocks (with for loops)."""
	loop_info = get_loop_info(block, data_key, state["standard_props_stack"])

	tag.append(f"{{% for {loop_info['loop_var']} in {loop_info['iterator_key']} %}}")

	child = block.get("children")[0]
	child, component_id = extend_block_with_component(child)

	child_props = process_block_props(child, loop_info["data_key"], state["standard_props_stack"])
	child_context = get_block_context(child, child_props, component_id)

	if block.get("dataKey", {}).get("comesFrom") == "props":
		data_key_key = block.get("dataKey").get("key")
		child_context["default_props"] = extract_loop_variables(data_key_key, state["standard_props_stack"])

	child_tag = build_tag(
		child, state, loop_info["data_key"], ancestor_font=ancestor_font, ancestor_italic=ancestor_italic
	)

	append_child_with_context(tag, child_tag, child_context)
	cleanup_props_stack(child_props, state["standard_props_stack"])

	tag.append("{% endfor %}")


def get_loop_info(block: dict, data_key: dict | None, props_stack: dict) -> dict:
	"""
	Get loop information (variable name, iterator, data_key).

	Returns:
		Dict with keys: loop_var, iterator_key, data_key
	"""
	data_key_config = block.get("dataKey", {})
	iterator_key = data_key_config.get("key")
	comes_from = data_key_config.get("comesFrom", "dataScript")

	if comes_from == "props":
		loop_vars = extract_loop_variables(iterator_key, props_stack)
		loop_var = ", ".join(loop_vars)  # "item" or "key, value"
		safe_key = jinja_safe_key(f"props.{iterator_key}")

		# For objects, iterate over items()
		if len(loop_vars) > 1:
			safe_key = f"{safe_key}.items()"

		return {"loop_var": loop_var, "iterator_key": safe_key, "data_key": data_key}

	elif comes_from == "componentData":
		return {
			"loop_var": "component",
			"iterator_key": jinja_safe_key(f"component.{iterator_key}"),
			"data_key": data_key,
		}

	else:  # dataScript
		if data_key:
			full_key = f"{extract_data_key(data_key)}.{iterator_key}"
		else:
			full_key = iterator_key

		if not is_safe_data_key(full_key):
			loop_var = f"key_invalid_{block.get('blockId', 'x')}"
			return {
				"loop_var": loop_var,
				"iterator_key": "[]",
				"data_key": {"key": loop_var, "comesFrom": "dataScript"},
			}

		loop_var = f"key_{full_key.replace('.', '__')}"

		return {
			"loop_var": loop_var,
			"iterator_key": jinja_safe_key(full_key),
			"data_key": {"key": loop_var, "comesFrom": "dataScript"},
		}


def extract_loop_variables(key: str, props_stack: dict) -> list[str]:
	"""Extract loop variable names based on prop type (array or object)."""
	if key not in props_stack:
		return []

	prop_info = props_stack[key][-1]
	standard_options = prop_info.get("propOptions", {})
	prop_type = standard_options.get("type")

	if prop_type == "array":
		return ["item"]  # TODO: allow custom item name
	elif prop_type == "object":
		return ["key", "value"]  # TODO: allow custom key/value names

	return []


def get_visibility_condition_key(block: dict, data_key: dict | None) -> str | None:
	"""Get the Jinja key for visibility condition."""
	visibility_condition = block.get("visibilityCondition")
	if not visibility_condition:
		return None

	# Handle string format (legacy)
	if isinstance(visibility_condition, str):
		key = visibility_condition
		comes_from = "dataScript"
	else:
		key = visibility_condition.get("key")
		comes_from = visibility_condition.get("comesFrom", "dataScript")

	if not key:
		return None

	return get_binding_key(key, comes_from, data_key)


def escape_raw_text_end_tag(content: str, tag: str) -> str:
	pattern = rf"</{re.escape(tag)}(?=[\t\n\f\r />])"
	return re.sub(pattern, lambda match: match.group().replace("/", r"\/", 1), content, flags=re.IGNORECASE)


def create_client_script_tag(state: dict, script_id: str, script: dict) -> bs.Tag:
	"""Register a client script globally (once) and return its per-block tag."""
	if script["type"] == "JavaScript":
		if script_id not in state["used_block_scripts"]:
			block_script = escape_raw_text_end_tag(script["script"], "script")
			state["global_script_tag"].append(
				f"async function client_script_{script_id}(component_data, props) {{{block_script}}}\n"
			)
			state["used_block_scripts"].add(script_id)

		script_tag = state["soup"].new_tag("script")
		invocation = (
			f"(client_script_{script_id}).call("
			f"document.querySelector('[data-block-uid=\"{{{{ unique_hash }}}}\"]'), "
			f"{{{{ (component.component_data if component is defined else {{}}) | to_safe_json }}}}, "
			f"{{{{ (props if props is defined else {{}}) | to_safe_json }}}}"
			f");"
		)
		script_tag.string = invocation
		return script_tag

	style_tag = state["soup"].new_tag("style")
	block_style = escape_raw_text_end_tag(script["script"], "style")
	style_tag.string = f"@scope {{ {block_style} }}"
	return style_tag


def attach_client_script(tag: bs.Tag, block: dict, state: dict):
	"""Attach client-side JavaScript/CSS to the block."""
	client_script = block.get("clientScript")
	if client_script is None:
		client_script = {"js": block.get("blockClientScript")}
	scripts = [
		{"script": client_script.get("js"), "type": "JavaScript"},
		{"script": client_script.get("css"), "type": "CSS"},
	]
	scripts = [script for script in scripts if script["script"]]

	if not scripts:
		return

	tag.attrs["data-block-uid"] = "{{ unique_hash }}"

	for script in scripts:
		script_id = hashlib.sha256(script["script"].encode()).hexdigest()[:16]
		tag.append(create_client_script_tag(state, script_id, script))


def append_child_with_context(parent: bs.Tag, child: bs.Tag, context: dict):
	"""Append child tag with proper Jinja context wrapping."""
	# Generate unique hash for this block instance
	# This is unique for each block irrespective of loops or components
	parent.append("{% with unique_hash = (loop.index if loop is defined else 0) | hash %}")
	parent.append(f"{{% with block_id = '{context['block_id']}' %}}")

	if context.get("default_props"):
		props_str = ", ".join([f"'{var}': {var}" for var in context["default_props"]])
		parent.append(f"{{% with passed_down_props = passed_down_props | combine({{ {props_str} }}) %}}")
		parent.append("{% with props = passed_down_props %}")

	all_props_literal = to_jinja_literal(context["all_props"])
	passed_down_literal = to_jinja_literal(context["passed_down_props"])

	parent.append(f"{{% with props = {all_props_literal} | combine(passed_down_props) %}}")
	parent.append(f"{{% with passed_down_props = passed_down_props | combine({passed_down_literal}) %}}")

	if context.get("visibility_key"):
		parent.append(f"{{% if {context['visibility_key']} %}}")

	if context.get("component_id"):
		component_id_literal = to_jinja_literal(context["component_id"])
		parent.append(f"{{% with component = get_component_data({component_id_literal}, props) %}}")

	parent.append(child)

	if context.get("component_id"):
		parent.append("{% endwith %}")

	if context.get("visibility_key"):
		parent.append("{% endif %}")

	parent.append("{% endwith %}")
	parent.append("{% endwith %}")

	if context.get("default_props"):
		parent.append("{% endwith %}{% endwith %}")

	parent.append("{% endwith %}")
	parent.append("{% endwith %}")


def set_dynamic_content_placeholders(block: dict, data_key: dict | None = None):
	"""Apply dynamic content placeholders to block attributes and styles."""
	for binding in group_bindings_by_target(block):
		keys = resolve_binding_keys(binding, data_key)
		property_name = binding[0].get("property")
		value_type = binding[0].get("type")

		if value_type == "attribute":
			attributes = block.setdefault("attributes", {})
			custom_attributes = block.setdefault("customAttributes", {})
			if property_name in custom_attributes:
				current_value = custom_attributes.get(property_name, "") or ""
				custom_attributes[property_name] = build_placeholder(keys, current_value, keep_empty=True)
			else:
				current_value = attributes.get(property_name, "")
				attributes[property_name] = build_placeholder(keys, current_value)

		elif value_type == "style":
			attributes = block.setdefault("attributes", {})
			if not attributes.get("style"):
				attributes["style"] = ""

			css_property = camel_case_to_kebab_case(property_name)
			current_value = (block.get("baseStyles") or {}).get(property_name, "") or ""
			attributes["style"] += f"{css_property}: {build_placeholder(keys, current_value)};"

		elif value_type == "key" and not block.get("isRepeaterBlock"):
			current_value = block.get(property_name, "")
			block[property_name] = build_placeholder(keys, current_value, keep_empty=True)


def group_bindings_by_target(block: dict) -> list[list[dict]]:
	"""Group a block's bindings by (property, type), highest precedence first.

	The canvas resolver applies dataKey (the legacy single-binding field) first, then lets
	dynamicValues overwrite it, keeping the earlier value where a key does not resolve.
	"""
	bindings = {}
	for candidate in block.get("dynamicValues", []) or []:
		if not isinstance(candidate, dict):
			candidate = {"key": candidate, "type": "key", "property": candidate}
		if not candidate.get("key"):
			continue
		# a later entry for the same target overrides the ones before it
		bindings.setdefault((candidate.get("property"), candidate.get("type")), []).insert(0, candidate)

	block_data_key = block.get("dataKey") or {}
	if block_data_key.get("key"):
		signature = (block_data_key.get("property"), block_data_key.get("type"))
		bindings.setdefault(signature, []).append(block_data_key)

	return list(bindings.values())


def resolve_binding_keys(binding: list[dict], data_key: dict | None) -> list[str]:
	"""Jinja keys for one target, in precedence order and without repeats."""
	keys = []
	for candidate in binding:
		key = get_binding_key(candidate.get("key", ""), candidate.get("comesFrom", "dataScript"), data_key)
		if key not in keys:
			keys.append(key)
	return keys


def build_placeholder(keys: list[str], fallback_value, keep_empty: bool = False) -> str:
	"""Chain the keys into one placeholder so the first that resolves wins.

	Chaining inside a single expression, rather than applying a placeholder per key, keeps the raw
	expression out of its own fallback string, where it would leak to the page for falsy values.
	"""
	expression = f"'{escape_single_quotes(str(fallback_value))}'"
	for key in reversed(keys):
		if keep_empty:
			expression = f"{key} if {key} or {key} in ['', 0] else {expression}"
		else:
			expression = f"{key} or {expression}"
	return f"{{{{ {expression} }}}}"


def wrap_html_with_context(html: str, context: dict) -> str:
	"""
	Wrap HTML with Jinja context variables.

	#### Returns:
		HTML string
	"""
	all_props_literal = to_jinja_literal(context["all_props"])
	passed_down_literal = to_jinja_literal(context["passed_down_props"])

	# Set props contexts
	if context.get("component_id"):
		component_id_literal = to_jinja_literal(context["component_id"])
		html = (
			f"{{% with component = get_component_data({component_id_literal}, props) %}}{html}{{% endwith %}}"
		)
	html = f"{{% with props = {all_props_literal} %}}{html}{{% endwith %}}"
	html = f"{{% with passed_down_props = {passed_down_literal} %}}{html}{{% endwith %}}"

	return html


def extend_block_with_component(block: dict) -> tuple[dict, str | None]:
	if not block.get("extendedFromComponent"):
		return block, None

	component_id = block.get("extendedFromComponent")
	component_version = block.get("componentVersion")
	component = resolve_component(component_id, component_version)
	if not component:
		return block, None

	component_block = frappe.parse_json(component.get("block") or "{}")
	if component_block:
		extend_block(component_block, block)

		return component_block, component_id

	return block, None


def wrap_with_media_query(style_string, device):
	if device == "mobile":
		return f"@media only screen and (max-width: {MOBILE_BREAKPOINT}px) {{ {style_string} }}"
	elif device == "tablet":
		return f"@media only screen and (max-width: {DESKTOP_BREAKPOINT - 1}px) {{ {style_string} }}"
	return style_string


def get_style(style_obj):
	def _css_value(key, value):
		if key == "fontFamily" and isinstance(value, str):
			value = value.strip("'\"").replace(" ", "\\ ")
		return sanitize_style_value(value)

	return (
		"".join(
			f"{camel_case_to_kebab_case(key)}: {_css_value(key, value)};"
			for key, value in style_obj.items()
			if value is not None and value != "" and not key.startswith("__")
		)
		if style_obj
		else ""
	)


def append_style(style_obj, style_tag, style_class, device="desktop"):
	style = get_style(style_obj)
	if not style:
		return
	style_string = f".{style_class} {{ {style} }}"
	style_tag.append(wrap_with_media_query(style_string, device))


def append_state_style(style_obj, style_tag, style_class, device="desktop"):
	for key, value in style_obj.items():
		if ":" in key:
			state, property = key.split(":", 1)
			css_property = camel_case_to_kebab_case(property)
			style_string = f".{style_class}:{state} {{ {css_property}: {value}; }}"
			style_tag.append(wrap_with_media_query(style_string, device))


def get_font_family(font: str) -> str:
	"""Return the first family from a CSS font stack (e.g. 'Inter, sans-serif' -> 'Inter').
	A Font design token (var(--id)) resolves to its family so the Google Fonts
	links include tokenized families."""
	font = resolve_font_token(font)
	return font.split(",")[0].strip().strip("'\"")


def resolve_font_token(font: str) -> str:
	match = re.match(r"\s*var\(\s*(--[^),\s]+)", font or "")
	if not match:
		return font
	from builder.builder.doctype.builder_token.builder_token import get_css_variables

	# the cached token map, so a page full of tokenized fonts is not a query each
	css_variables, _ = get_css_variables()
	return css_variables.get(match.group(1), "")


def set_fonts(styles, font_map, inherited_font=None):
	weight_map = {
		"thin": "100",
		"extralight": "200",
		"light": "300",
		"normal": "400",
		"medium": "500",
		"semibold": "600",
		"bold": "700",
		"extrabold": "800",
		"black": "900",
	}
	system_fonts = {
		"arial",
		"helvetica",
		"times new roman",
		"times",
		"courier new",
		"courier",
		"verdana",
		"georgia",
		"palatino",
		"garamond",
		"bookman",
		"comic sans ms",
		"comic sans",
		"trebuchet ms",
		"arial black",
		"impact",
		"sans-serif",
		"serif",
		"monospace",
		"cursive",
		"fantasy",
		"system-ui",
		"intervar",  # loaded by default via reset.css
	}
	for style in styles:
		font = style.get("fontFamily")
		if not font and style.get("fontWeight") and inherited_font:
			# fontWeight is set but fontFamily is not — use explicitly passed ancestor font
			font = inherited_font
		if font:
			# Use the first family from a fallback list, e.g. "Inter, sans-serif" -> "Inter"
			font = get_font_family(font)

			# Skip system fonts and unresolvable font tokens
			if not font or font.lower() in system_fonts:
				continue

			weight = str(style.get("fontWeight") or "400").lower()
			weight = weight_map.get(weight, weight)

			# Ensure weight is a valid integer
			try:
				weight = int(weight)
			except (ValueError, TypeError):
				weight = 400

			if font in font_map:
				if weight not in font_map[font]["weights"]:
					font_map[font]["weights"].append(weight)
					font_map[font]["weights"].sort()
			else:
				font_map[font] = {"weights": [weight]}


def normalize_font_weights(font_map: dict) -> None:
	"""Make each font's weights render-ready for the Google Fonts request: numeric,
	deduped, sorted, and always including 400 so the regular face is loaded."""
	for options in font_map.values():
		weights = {int(weight) for weight in options.get("weights", [])}
		weights.add(400)
		options["weights"] = sorted(weights)


def register_italic_font(font_map: dict, font: str | None, weight=400) -> None:
	"""Record that a collected font is used in italic at `weight`. Fonts that
	set_fonts skipped (system fonts, CSS stacks) are ignored here too."""
	options = font_map.get(font) if font else None
	if options is None:
		return
	try:
		weight = int(str(weight))
	except (TypeError, ValueError):
		weight = 400
	italics = options.setdefault("italics", [])
	if weight not in italics:
		italics.append(weight)
		italics.sort()


def get_google_font_urls(font_map: dict) -> list[str]:
	"""Build one combined Google Fonts stylesheet URL per font family.

	Families used in italic get the `ital` axis at every weight the family is
	used at: an <em> or <i> inherits whatever weight surrounds it, which the
	renderer doesn't track. Faces only download when text uses them, and css2
	silently drops tuples a family doesn't ship, so no font catalog is needed."""
	normalize_font_weights(font_map)
	urls = []
	for font, options in font_map.items():
		family = quote_plus(font)
		italics = sorted({*options["weights"], *(int(weight) for weight in options.get("italics", []))})
		if options.get("italics"):
			tuples = [f"0,{weight}" for weight in options["weights"]]
			tuples += [f"1,{weight}" for weight in italics]
			axis = ";".join(tuples)
			urls.append(f"https://fonts.googleapis.com/css2?family={family}:ital,wght@{axis}&display=swap")
		else:
			weights = ";".join(str(weight) for weight in options["weights"])
			urls.append(f"https://fonts.googleapis.com/css2?family={family}:wght@{weights}&display=swap")
	return urls


def set_fonts_from_html(soup, font_map):
	# get font-family from inline styles
	for tag in soup.find_all(style=True):
		styles = tag.attrs.get("style").split(";")
		for style in styles:
			if "font-family" in style:
				font = get_font_family(style.split(":")[1])
				if font:
					font_map[font] = {"weights": [400]}


def extend_block(block, overridden_block):
	# children are normalized by the recursive extend_block call below
	merge_raw_styles_into_base_styles(block)
	merge_raw_styles_into_base_styles(overridden_block)
	normalize_legacy_block_client_script(block)
	normalize_legacy_block_client_script(overridden_block)

	block.setdefault("baseStyles", {}).update(overridden_block.get("baseStyles") or {})
	block.setdefault("mobileStyles", {}).update(overridden_block.get("mobileStyles") or {})
	block.setdefault("tabletStyles", {}).update(overridden_block.get("tabletStyles") or {})
	block.setdefault("attributes", {}).update(overridden_block.get("attributes") or {})

	dynamicValues = overridden_block.get("dynamicValues") or []
	dynamicValuesProperties = [dv.get("property") for dv in dynamicValues]
	for dv in block.get("dynamicValues", []) or []:
		if dv.get("property") in dynamicValuesProperties:
			continue
		dynamicValues.append(dv)
	block["dynamicValues"] = dynamicValues

	if overridden_block.get("element"):
		block["element"] = overridden_block["element"]

	if overridden_block.get("visibilityCondition"):
		block["visibilityCondition"] = overridden_block.get("visibilityCondition")

	if not block.get("customAttributes"):
		block["customAttributes"] = {}
	block["customAttributes"].update(overridden_block.get("customAttributes", {}))

	block.setdefault("classes", []).extend(overridden_block.get("classes") or [])

	if not block.get("props"):
		block["props"] = {}
	block["props"].update(overridden_block.get("props", {}))

	if block.get("clientScript") or overridden_block.get("clientScript"):
		block.setdefault("clientScript", {}).update(overridden_block.get("clientScript", {}))

	dataKey = overridden_block.get("dataKey", {})
	if not block.get("dataKey"):
		block["dataKey"] = {}
	if dataKey:
		block["dataKey"].update({k: v for k, v in dataKey.items() if v is not None and v != ""})
	if overridden_block.get("innerHTML"):
		block["innerHTML"] = overridden_block["innerHTML"]
	component_children = block.get("children", []) or []
	overridden_children = overridden_block.get("children", []) or []
	extended_children = []
	for overridden_child in overridden_children:
		component_child = next(
			(
				child
				for child in component_children
				if child.get("blockId")
				in [
					overridden_child.get("blockId"),
					overridden_child.get("referenceBlockId"),
				]
			),
			None,
		)
		if component_child:
			extended_children.append(extend_block(copy.deepcopy(component_child), overridden_child))
		else:
			extended_children.append(overridden_child)
	block["children"] = extended_children
	return block


# a live page keeps its route when a staging page shares it
@redis_cache(ttl=60 * 60)
def find_page_with_path(route):
	pages = frappe.get_all(
		"Builder Page",
		filters={"route": route},
		or_filters=SERVED_PAGE_FILTERS,
		order_by="published desc, published_at desc, creation desc",
		limit=1,
		pluck="name",
	)
	return pages[0] if pages else None


# clear_route_cache calls get_web_pages_with_dynamic_routes.clear_cache on every save, and Frappe's
# DocumentPage calls this name through the get_web_pages_with_dynamic_routes hook: keep both
@redis_cache(ttl=60 * 60)
def get_web_pages_with_dynamic_routes() -> list[dict]:
	"""Served pages with a dynamic route, without those a hosting app refuses for every request
	(builder_can_serve_page with no path), so neither Builder nor Frappe can match them"""
	pages = frappe.get_all(
		"Builder Page",
		fields=["name", "route", "modified"],
		filters={"dynamic_route": 1},
		or_filters=SERVED_PAGE_FILTERS,
		# the renderer serves the first match, so live pages come before staging ones
		order_by="published desc, published_at desc, creation desc",
		update={"doctype": "Builder Page"},
	)
	return [page for page in pages if can_serve_page(page.name, None)]


def refused_preview_html(page: str, problems: list[str]) -> str:
	"""What a preview shows for a page the hosting app refuses to render: the problems, and nothing of the page"""
	escape = frappe.utils.escape_html
	items = "".join(f"<li>{escape(problem)}</li>" for problem in problems)
	return (
		"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Preview refused</title></head>"
		f"<body><h1>{escape(page)} cannot be previewed here</h1><ul>{items}</ul></body></html>"
	)


def db_errors() -> tuple[type[Exception], ...]:
	"""What a query raises when the schema lags the code, or the database is not there to ask"""
	return (
		frappe.db.ProgrammingError,
		frappe.db.OperationalError,
		frappe.db.InternalError,
		frappe.db.InterfaceError,
	)


# one name serves every lookup: a savepoint of the same name shadows the one before it
LOOKUP_SAVEPOINT = "builder_page_lookup"


def db_lookup(lookup, *args, default=None):
	"""`lookup(*args)`, or `default` when the database refuses the query (db_errors), as it does for Builder
	code deployed ahead of its migrate. The lookup runs in a savepoint that a refusal rolls back to: on
	Postgres a failed statement aborts the whole transaction, and every later query of the request (the
	site's own www page included) would fail with it."""
	try:
		frappe.db.savepoint(LOOKUP_SAVEPOINT)
		result = lookup(*args)
		frappe.db.release_savepoint(LOOKUP_SAVEPOINT)
		return result
	except db_errors():
		with suppress(*db_errors()):
			frappe.db.rollback(save_point=LOOKUP_SAVEPOINT)
		return default


def resolve_path(path):
	# under frappe.page the editor path always opens the editor: a tenant page routed builder/* or :slug
	# must never render in its place on the app host
	if is_mounted() and (editor := resolve_editor_path(path)):
		return editor
	try:
		if db_lookup(serves_page_at, path, default=False):
			return path
	except Exception:
		pass

	return resolve_editor_path(path) or original_resolve_path(path)


def serves_page_at(path) -> bool:
	"""Whether a Builder Page answers `path`, by its route or a dynamic one. A page a hosting app refuses here
	(builder_can_serve_page) leaves the path to the editor and Frappe."""
	if (page := find_page_with_path(path)) and can_serve_page(page, path):
		return True
	dynamic_rules = [ColonRule(f"/{d.route}", endpoint=d.name) for d in get_web_pages_with_dynamic_routes()]
	return bool((page := evaluate_dynamic_routes(dynamic_rules, path)) and can_serve_page(page, path))


def resolve_editor_path(path):
	builder_path = get_builder_path()
	rules = [
		Rule(f"/{builder_path}", endpoint="_builder"),
		Rule(f"/{builder_path}/<path:app_path>", endpoint="_builder"),
	]
	return evaluate_dynamic_routes(rules, path)


def reset_with_component(block, extended_with_component, component_children):
	reset_block(block)
	block["children"] = []
	for component_child in component_children or []:
		component_child_id = component_child.get("blockId")
		child_block = reset_block(component_child)
		child_block["isChildOfComponent"] = extended_with_component
		child_block["referenceBlockId"] = component_child_id
		block["children"].append(child_block)
		if child_block.get("extendedFromComponent"):
			resolved = resolve_component(
				child_block.get("extendedFromComponent"), child_block.get("componentVersion")
			)
			if resolved:
				nested_block = frappe.parse_json(resolved.get("block") or "{}")
				reset_with_component(
					child_block, child_block.get("extendedFromComponent"), nested_block.get("children")
				)
			else:
				reset_with_component(child_block, extended_with_component, child_block.get("children"))
		else:
			reset_with_component(child_block, extended_with_component, child_block.get("children"))


def reset_block(block):
	block["blockId"] = frappe.generate_hash(length=8)
	block["innerHTML"] = None
	block["element"] = None
	block["baseStyles"] = {}
	block["mobileStyles"] = {}
	block["tabletStyles"] = {}
	block["attributes"] = {}
	block["customAttributes"] = {}
	block["classes"] = []
	block["dataKey"] = {}
	block["props"] = {}
	block["dynamicValues"] = []
	block["clientScript"] = {}
	block.pop("blockClientScript", None)
	return block


def normalize_legacy_block_client_script(block):
	if not block.get("clientScript") and block.get("blockClientScript"):
		block["clientScript"] = {"js": block.get("blockClientScript")}


def extract_data_key(data_key):
	if isinstance(data_key, str):
		return data_key
	elif isinstance(data_key, dict):
		return data_key.get("key")
	return None


# A data key is a dotted path of Jinja-safe identifiers (e.g. "features" or "props.items").
# Anything else (spaces, commas, brackets — e.g. an array stringified to "[object Object],...")
# would generate invalid Jinja and crash the page render.
SAFE_DATA_KEY = re.compile(r"^\w[\w.]*$")


def is_safe_data_key(key) -> bool:
	return isinstance(key, str) and bool(SAFE_DATA_KEY.match(key))


def jinja_safe_key(key, missing="{}"):
	# convert a.b to (a or {})['b'] to avoid undefined error in jinja; subscripts fall back to
	# attributes, so objects and dates resolve too, and the last segment falls back to `missing`
	if not is_safe_data_key(key):
		# render nothing rather than emitting a broken Jinja expression
		return missing
	keys = key.split(".")
	expr = f"({keys[0]} or {{}})"
	for k in keys[1:-1]:
		expr = f"({expr}['{k}'] or {{}})"
	if len(keys) > 1:
		last = f"{expr}['{keys[-1]}']"
		# the attribute fallback can land on a method, like str.title or dict.items
		expr = f"({missing} if {last} is callable else {last})"
	return expr


def to_jinja_literal(obj):
	# detect Jinja expressions inside strings (e.g. "{{ sample }}")
	if isinstance(obj, str):
		stripped = obj.strip()
		if re.fullmatch(r"{{\s*.*?\s*}}", stripped):
			# remove the {{ }} so Jinja receives the variable
			inner = stripped[2:-2].strip()
			return inner  # returned unquoted
		return repr(obj)

	if obj is True:
		return "True"
	if obj is False:
		return "False"
	if obj is None:
		return "None"

	if isinstance(obj, dict):
		parts = []
		for k, v in obj.items():
			parts.append(f"{to_jinja_literal(k)}: {to_jinja_literal(v)}")
		return "{ " + ", ".join(parts) + " }"

	if isinstance(obj, list | tuple):
		return "[ " + ", ".join(str(to_jinja_literal(i)) for i in obj) + " ]"

	return repr(obj)


def parse_static_value(value: str, prop_type: str) -> Any:
	"""Parse static value based on property type."""
	match prop_type:
		case "string" | "select":
			return str(value)
		case "number":
			try:
				number = float(value)
			except (ValueError, TypeError):
				return None
			# past 2**53 floats aren't exact, so an int would print digits the value doesn't have
			return int(number) if number.is_integer() and abs(number) < 2**53 else number
		case "boolean":
			if isinstance(value, bool):
				return value
			if str(value).lower() in ["true", "1"]:
				return True
			elif str(value).lower() in ["false", "0"]:
				return False
			return None
		case "array" | "object":
			try:
				return frappe.parse_json(value)
			except Exception:
				return None
		case _:
			return str(value)
