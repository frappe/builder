"""Reusable components — promote what's already built into a Builder Component.

`extract_component` promotes an already-designed block on the open page. No
LLM call — the copy is pixel-exact, which is the point: shared chrome (header,
footer, CTA banner) must be identical on every page, and after extraction it
lives in ONE place every page embeds. `edit_component` changes that one place and
syncs every page that embeds it."""

import copy
from typing import TYPE_CHECKING

import frappe

from builder.ai.agent.page.workspace import on_pages
from builder.ai.agent.registry import Tool
from builder.utils import compact_json

if TYPE_CHECKING:
	from builder.ai.agent.loop import AgentRunner


def run_extract_component(ctx: "AgentRunner", args: dict) -> str:
	from builder.ai.agent.tree import WorkingTree

	block_id = (args.get("block_id") or "").strip()
	name = (args.get("component_name") or "").strip()
	if not block_id or not name:
		return "FAILED: pass block_id (the block's ref) and component_name."
	root = ctx.workspace.root if ctx.workspace else None
	if not isinstance(root, dict):
		return "FAILED: no page is open."
	tree = copy.deepcopy(root)
	view = WorkingTree(tree)
	target = view.resolve(block_id)
	if target is None:
		return f"FAILED: block_id '{block_id}' not found{view.id_hint(block_id)}"
	block_id = target["blockId"]
	if target is tree:
		return "FAILED: can't extract the page root — pick a section (e.g. the header)."
	if target.get("extendedFromComponent") or target.get("isChildOfComponent"):
		return "FAILED: that block already belongs to a component — embed or edit that component instead."
	parent = view.parent_of(block_id)
	if parent is None:
		return f"FAILED: block_id '{block_id}' has no parent in the tree."
	from builder.ai.page_writer import component_instance_children

	component_id = create_component_doc(name, target)
	# Swap the subtree for an instance SKELETON — the same shape the editor's own
	# Save As Component persists (extendWithComponent + resetBlock): overrides
	# wiped so later component edits propagate to this page too, and every child
	# mapped to its component twin via referenceBlockId (the published renderer's
	# extend_block walks the PAGE children, so an empty instance renders empty).
	instance = {
		"blockId": target.get("blockId"),
		"element": target.get("element") or "div",
		"blockName": target.get("blockName") or name,
		"extendedFromComponent": component_id,
		"children": component_instance_children(component_id),
	}
	children = parent["children"]
	children[next(i for i, c in enumerate(children) if c.get("blockId") == block_id)] = instance
	# The open editor fetches the new component in its own request as soon as it gets the
	# instance, and keeps "Component Missing" for good if the row isn't committed yet.
	# Nothing after this may raise: the loop's savepoint is gone.
	frappe.db.commit()  # nosemgrep
	ctx.workspace.queue_client_op({"tool_name": "set_page_blocks", "args": {"blocks": tree}})
	return (
		f"Extracted '{name}' as Builder Component {component_id}; the block is now an instance of it. "
		f"Embed it on any page as a block `div use({component_id})`; its inner blocks are no longer "
		"page blocks, so later changes to it go through the component (edit_component), not page edits."
	)


def create_component_doc(name: str, block: dict) -> str:
	block = copy.deepcopy(block)
	# A component must not carry page-flow positioning (same strip as the editor's
	# own Save As Component).
	for style_key in ("baseStyles", "mobileStyles", "tabletStyles"):
		styles = block.get(style_key)
		if isinstance(styles, dict):
			for prop in ("left", "top", "position"):
				styles.pop(prop, None)
	component_id = frappe.generate_hash(length=12)
	frappe.get_doc(
		{
			"doctype": "Builder Component",
			"component_name": name,
			"component_id": component_id,
			"block": compact_json(block),
		}
	).insert(ignore_permissions=True)
	return component_id


def run_edit_component(ctx: "AgentRunner", args: dict) -> str:
	"""Apply a markup edit script to a Builder Component's own definition, save it and
	sync every page that embeds it."""
	from builder.ai.agent.edits import EditScript
	from builder.ai.agent.tree import ComponentTree

	component_id = (args.get("component_id") or "").strip()
	script = args.get("ops") or ""
	if not component_id or not script.strip():
		return "FAILED: pass component_id and an ops script."
	if not frappe.db.exists("Builder Component", component_id):
		return f"FAILED: Builder Component '{component_id}' not found. query_records('Builder Component') lists them."
	component = frappe.get_doc("Builder Component", component_id)
	if not component.has_permission("write"):
		return "FAILED: you don't have permission to edit Builder Components."
	tree = ComponentTree(frappe.parse_json(component.block or "{}"), component_id)
	if not isinstance(tree.root, dict) or not tree.root:
		return f"FAILED: component {component_id} has no readable block tree."
	report, accepted = EditScript(tree).run(script)
	if not accepted:
		return f"FAILED: nothing changed.\n{report}"
	component.block = compact_json(tree.root)
	component.save()
	pages = component.sync_component()
	refresh_open_page(ctx, pages)
	return f"Saved component {component_id} and synced {len(pages)} page(s) that embed it, published ones included.\n{report}"


def refresh_open_page(ctx: "AgentRunner", synced_pages: list[str]) -> None:
	"""The sync rewrote the open page in the database; point the working tree and canvas at it."""
	from builder.ai.page_writer import load_page_root

	page_id = getattr(ctx, "page_id", None)
	if page_id in synced_pages and (root := load_page_root(page_id)):
		ctx.workspace.queue_client_op({"tool_name": "set_page_blocks", "args": {"blocks": root}})


edit_component_tool = Tool(
	name="edit_component",
	label=("Updating a shared component", "Updated a shared component"),
	skill="components",
	side="server",
	available=on_pages,
	description=(
		"Change a Builder Component's OWN definition and sync it to every page that embeds it. This "
		"is how shared chrome changes site-wide: rename or add a nav link, restyle the footer, declare "
		"a new prop. Edits on a page's instance refs only override that one page. The script is "
		"edit_page's, with the component's internal refs: the @refs get_document('Builder Component', "
		"id) shows, which are also the of() values on a page's instance children. On the component "
		"root, props(name=default) declares the component's props, and js |/css | work on any block. "
		"Put every change to one component in ONE call. Published pages that embed it update immediately."
	),
	parameters={
		"type": "object",
		"properties": {
			"component_id": {"type": "string", "description": "The Builder Component's component_id."},
			"ops": {"type": "string", "description": "The edit script, as for edit_page."},
		},
		"required": ["component_id", "ops"],
	},
	handler=run_edit_component,
)

extract_component_tool = Tool(
	name="extract_component",
	label=("Making a reusable component", "Made a reusable component"),
	side="server",
	available=on_pages,
	description=(
		"Promote an already-built block (with all its children) into a reusable Builder Component — "
		"a pixel-exact copy, no regeneration. The original block becomes an instance of it. Use it when "
		"a designed section should be SHARED across pages (the header/nav, the footer, a CTA banner): "
		"extract once, then embed on other pages as a block `div use(<id>)`, header first, "
		"footer last. Every page then stays identical, and one component edit updates all of them. "
		"Unless the user asked for it, offer it rather than doing it: it changes how they edit the site."
	),
	parameters={
		"type": "object",
		"properties": {
			"block_id": {
				"type": "string",
				"description": "The block's @ref (from read_page).",
			},
			"component_name": {
				"type": "string",
				"description": "Human-readable name, e.g. 'Site Header'.",
			},
		},
		"required": ["block_id", "component_name"],
	},
	handler=run_extract_component,
)

TOOLS = [extract_component_tool, edit_component_tool]
