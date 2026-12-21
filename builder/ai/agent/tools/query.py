"""Page reads: the open page (whole, or one block with its images) and the site's
other pages as read-only references, all in page markup (builder/ai/markup.py).
A reference read is how "match the rest of the site" is answered from the site's
real design instead of the model's priors.
"""

import re
from typing import TYPE_CHECKING

import frappe

from builder.ai import markup
from builder.ai.agent.page.context import render_page_context
from builder.ai.agent.registry import Tool
from builder.ai.agent.selectors import block_label, design_digest, find_block, walk_blocks

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext


def read_open_block(ctx: "ToolContext", ref: str, show_image: bool) -> str:
	root = ctx.workspace.root
	block = find_block(root, ref) if root else None
	if block is None:
		return f"No block found with ref {ref}."
	result = f"Block {ref} with its subtree:\n{markup.dump_block(block, refs=markup.short_refs(root), set_prefix=None)}"
	if show_image:
		from builder.ai.agent.tools.preview import attach_block_images

		result += "\n" + attach_block_images(ctx, block)
	return result


# each read is thousands of tokens: bound a sweep of the whole site, yet leave room
# to read every page a site-wide edit (a footer on each page) has to touch
MAX_PAGE_READS_PER_TURN = 6


def resolve_page_reference(ref: str) -> tuple[str | None, str]:
	"""A page named ANY way users name pages — doc id, route, page title, or a
	pasted URL (editor link or published address) — resolved to a Builder Page id.
	Uniform addressing keeps ONE general read tool instead of a tool per shape.
	Returns (page_id, "") or (None, why)."""
	from urllib.parse import urlparse

	ref = (ref or "").strip().strip("<>")
	if not ref:
		return None, "pass a page id, route, page title, or a URL of this site"
	if "://" in ref:
		parsed = urlparse(ref)
		site_host = urlparse(frappe.utils.get_url()).netloc
		if parsed.netloc and parsed.netloc != site_host:
			return None, (
				f"'{parsed.netloc}' is not this site ({site_host}) — an EXTERNAL page. Read its "
				"content with read_url (source material, not something you can edit)"
			)
		path = (parsed.path or "").strip("/")
		editor_prefix = (frappe.conf.builder_path or "builder") + "/page/"
		ref = path[len(editor_prefix) :].split("/")[0] if path.startswith(editor_prefix) else path
	if frappe.db.exists("Builder Page", ref):
		return ref, ""
	# Routes are stored both with and without a leading slash — match either.
	# Several pages can share a route (drafts of a redesign); the one serving the
	# route — published, most recently touched — is the one a reference means.
	prefer_live = "published desc, modified desc"
	bare = ref.lstrip("/")
	if name := frappe.db.get_value(
		"Builder Page", {"route": ("in", (bare, f"/{bare}"))}, order_by=prefer_live
	):
		return name, ""
	if name := frappe.db.get_value("Builder Page", {"page_title": ref}, order_by=prefer_live):
		return name, ""
	return None, f"no page on this site has id, route, or title '{ref}'"


def run_read_page(ctx: "ToolContext", args: dict) -> str:
	if ref := (args.get("ref") or "").strip():
		return read_open_block(ctx, ref, bool(args.get("show_image")))
	page_id, why = resolve_page_reference(args.get("page_id") or ctx.workspace.page_id or "")
	if page_id is None:
		return (
			f"FAILED: {why}. Find it with query_records('Builder Page', fields=['name', "
			"'route', 'page_title'], filters={'page_title': ['like', '%<word>%']})."
		)
	if page := ctx.workspace.pages.get(page_id):
		parts = [
			render_page_context(page.root, ctx.workspace.focus_block_ids, ctx.workspace.style_sets),
			render_scripts(page_id),
			ctx.workspace.new_page_skill(ctx) if page is ctx.workspace.page else "",
		]
		return "\n\n".join(part for part in parts if part) or "The open page has no blocks yet."
	if ctx.workspace.page_read_count >= MAX_PAGE_READS_PER_TURN:
		return "Page-read limit reached for this turn: work with the references you have."
	ctx.workspace.page_read_count += 1

	from builder.ai.page_writer import load_page_root

	title, route = frappe.db.get_value("Builder Page", page_id, ["page_title", "route"])
	label = f"Page '{title or page_id}' (route: {route})"
	root = load_page_root(page_id)
	if root is None:
		return f"{label} has no blocks yet."
	components = render_components(root)
	fonts_missing = font_warning(root)
	digest = design_digest(root)
	prefix = "abcdefgh"[(ctx.workspace.page_read_count - 1) % 8]
	header = (
		f"{label}: another page of this site, not open this turn. To change it, open it with "
		f"open_workspace('builder/page', '{page_id}'): its outline comes back with the refs edit_page takes."
	)
	parts = [
		header,
		render_reference(root, digest, prefix, ctx.workspace.style_sets, markup.short_refs(root)),
	]
	if fonts_missing:
		parts.append(fonts_missing)
	if components:
		parts.append(components)
	if scripts := render_scripts(page_id):
		parts.append(scripts)
	# For the generation step, which sees only the brief — and briefs lose exactly
	# this (geometry, font roles). See artifact.reference_geometry.
	if (reads := getattr(ctx.workspace, "reference_reads", None)) is not None:
		sections = (f"{label}:", layout_scaffold(root), digest, fonts_missing, components)
		reads.append("\n".join(section for section in sections if section))
	return "\n".join(parts)


# A reference read is a ONE-TIME tool result, not per-round context — it affords a
# far higher complete-structure budget than the page context's limit. Real pages
# (15-50k chars) always ship whole; only stress-fixture monsters fall back to the
# outline, which loses styles and is why the threshold errs high.
REFERENCE_FULL_LIMIT = 120_000
OUTLINE_LIMIT = 20_000  # a reference outline is for rhythm, not coverage — bound the tail
SCRIPT_LIMIT = 4_000  # per attached script


def render_reference(
	root: dict, digest: str, prefix: str, sets: dict | None = None, refs: dict | None = None
) -> str:
	"""Digest + structure. The digest leads so the design language survives even
	when the tree is big and only the outline ships. Style sets get the read's own
	prefix ($a1, $b1) so an edit can reuse a reference's sets by name."""
	digest = f"Design digest (base styles, with use counts):\n{digest}"
	full = markup.dump_block(root, refs=refs, set_prefix=prefix, sets=sets)
	if len(full) <= REFERENCE_FULL_LIMIT:
		return f"{digest}\n\nFull structure and styles (page markup):\n{full}"
	outline = markup.dump_block(root, refs=refs, styles=False, max_text=60)
	if len(outline) > OUTLINE_LIMIT:
		kept = outline[:OUTLINE_LIMIT].rsplit("\n", 1)[0]
		dropped = outline.count("\n") - kept.count("\n")
		outline = f"{kept}\n… ({dropped} more blocks; the rhythm above is representative)"
	return (
		f"{digest}\n\nThe page is extremely large, so its structure is an OUTLINE (styles "
		"omitted; the digest above carries them):\n" + outline
	)


LAYOUT_STYLE_KEYS = (
	"position",
	"display",
	"flexDirection",
	"alignItems",
	"flexWrap",
	"gridTemplateColumns",
	"width",
	"minWidth",
	"maxWidth",
	"height",
	"minHeight",
	"flex",
	"left",
	"top",
	"zIndex",
	"overflowX",
	"overflowY",
	"transition",
)

SCAFFOLD_DEPTH = 2  # root + panes + their immediate children: the shell, not the content
SCAFFOLD_MAX_LINES = 30


def layout_styles(block: dict) -> dict:
	return {k: v for k, v in (block.get("baseStyles") or {}).items() if k in LAYOUT_STYLE_KEYS}


def strip_tags(html: str) -> str:
	return re.sub(r"<[^>]+>", " ", html or "").strip()


def layout_scaffold(root: dict) -> str:
	"""The page-level geometry as indented lines — the HOW a prose brief loses."""
	lines = []
	for block, depth in walk_blocks(root):
		if depth > SCAFFOLD_DEPTH:
			continue
		if len(lines) == SCAFFOLD_MAX_LINES:
			lines.append("…")
			break
		name = block.get("blockName") or block.get("element") or "div"
		component = f" [component {c}]" if (c := block.get("extendedFromComponent")) else ""
		detail = ", ".join(f"{k}: {v}" for k, v in layout_styles(block).items())
		lines.append(f"{'  ' * depth}- {name}{component} {{{detail}}}")
	return "\n".join(lines)


def render_components(root: dict, on_open_page: bool = False) -> str:
	"""The layout contract of each embedded component. An instance block shows only
	overrides — the component's own root styles (a fit-content rail, a fixed strip)
	are what the page must NOT fight with wrappers and constraints. Honours each
	instance's pinned version: the contract must describe what THIS page renders,
	which is not always the live component."""
	from builder.builder.component_versions import resolve_component
	from builder.builder.doctype.builder_component.builder_component import get_component_prop_values

	# Deduped by (component, pinned version) — two instances of the SAME component
	# can validly pin different versions, and each renders its own. The FIRST
	# instance of each pair also contributes its per-instance overrides: how the
	# reference ADAPTS the shared chrome is as much the contract as its layout.
	instances: dict = {}
	for block, _depth in walk_blocks(root):
		if component := block.get("extendedFromComponent"):
			instances.setdefault((component, block.get("componentVersion")), block)
	if not instances:
		return ""
	pairs = list(instances)[:8]
	names = {
		row.name: row.component_name
		for row in frappe.get_all(
			"Builder Component",
			filters={"name": ("in", {component for component, _version in pairs})},
			fields=["name", "component_name"],
		)
	}
	lines = []
	for component_id, version in pairs:
		resolved = resolve_component(component_id, version)
		if not resolved:
			continue
		block = frappe.parse_json(resolved.get("block") or "{}")
		if not isinstance(block, dict):
			continue
		classes = block.get("classes") or []
		detail = ", ".join(f"{k}: {v}" for k, v in layout_styles(block).items()) or "no layout styles"
		hooks = f" — classes {classes}" if classes else ""
		lines.append(
			f"- {component_id} ('{names.get(component_id, component_id)}'): root {{{detail}}}{hooks}"
		)
		if texts := component_texts(block):
			lines.append(f"  default content: {' · '.join(repr(t) for t in texts)}")
		if props := get_component_prop_values(block):
			lines.append(f"  props (each instance sets its own values): {props}")
		if scripts := client_script_count(block):
			lines.append(
				f"  carries {scripts} client script(s) on its blocks — behaviour/styles ship "
				"with every embed; nothing to attach page-side"
			)
		if resolved.get("component_data_script"):
			lines.append(
				"  has a server data script (runs with the instance's props, fills component.* "
				f"bindings) — read it via get_document('Builder Component', '{component_id}')"
			)
		if overrides := instance_overrides(instances[(component_id, version)]):
			owner = "this page" if on_open_page else "the reference"
			lines.append(f"  {owner}'s instance overrides: {'; '.join(overrides)}")
	if not lines:
		return ""
	if on_open_page:
		preamble = (
			"Embedded components on this page (their ROOT styles are the layout contract — a "
			"component sizes itself; do not wrap or constrain it to force layout). An instance "
			"renders the component's DEFAULT content plus the overrides below; its internal "
			"blocks appear in the tree under it, of() naming the mirrored block. Adapt "
			"page-specific chrome through the declared props (props() on the instance root) "
			"or by overriding those children:"
		)
	else:
		preamble = (
			"Embedded components (their ROOT styles are the layout contract — a component "
			"sizes itself; do not wrap or constrain it to force layout). Embedding is HALF "
			"the job: an instance renders the component's DEFAULT content until the page "
			"overrides its children, and the overrides below are how the reference makes "
			"the shared chrome its own — mirror that pattern:"
		)
	return preamble + "\n" + "\n".join(lines)


def client_script_count(block: dict) -> int:
	return sum(
		1
		for child, _depth in walk_blocks(block)
		for kind in ("js", "css")
		if (child.get("clientScript") or {}).get(kind) or (kind == "js" and child.get("blockClientScript"))
	)


def component_texts(block: dict) -> list[str]:
	"""The component's default copy — what an embedding page must override."""
	texts = []
	for child, _depth in walk_blocks(block):
		if clean := strip_tags(child.get("innerHTML")):
			texts.append(clean[:30])
		if len(texts) == 6:
			break
	return texts


def instance_overrides(instance: dict) -> list[str]:
	"""Per-instance adjustments: replaced text, hidden parts, props, attributes."""
	from builder.builder.doctype.builder_component.builder_component import get_component_prop_values

	notes = []
	if props := get_component_prop_values(instance):
		notes.append(f"props {props}")
	if root_styles := visible_styles(instance.get("baseStyles")):
		hidden = " (HIDDEN — the page suppresses this chrome and builds its own variant nearby)"
		notes.append(f"root {root_styles}{hidden if root_styles.get('display') == 'none' else ''}")
	for child, _depth in walk_blocks(instance):
		if child is instance:
			continue
		ref = child.get("referenceBlockId") or child.get("blockId")
		if text := strip_tags(child.get("innerHTML")):
			notes.append(f"{ref} text → {text[:40]!r}")
		if styles := visible_styles(child.get("baseStyles")):
			notes.append(f"{ref} {styles}")
		if attrs := child.get("attributes"):
			notes.append(f"{ref} attrs {attrs}")
		if len(notes) >= 8:
			break
	return notes[:8]


def visible_styles(styles: dict | None) -> dict:
	return {k: v for k, v in (styles or {}).items() if not k.startswith("__")}


FONT_CHECK_TIMEOUT = 3
# Wall-clock budget for ALL probes of one read TOGETHER (they run in parallel);
# families that don't answer in time are simply not judged — fail open. A
# bounded synchronous wait is the right trade here: read_page is a model-facing
# tool inside multi-second agent turns (its own serialization costs more),
# and deferring the probe would drop the warning on the FIRST read of a
# reference — the read where an unresolvable font must be caught.
FONT_PROBE_BUDGET = 3
# A combined css2 request cannot replace per-family probes: multi-family mode
# answers 200 and silently DROPS unknown families.
FONT_PROBE_LIMIT = 5


def google_font_exists(family: str) -> bool:
	"""Bare probe: css2 answers 400 for a family Google Fonts does not ship.
	Raises on network trouble; caching and fail-open live in the caller."""
	from urllib.parse import quote_plus

	import requests

	return requests.head(
		f"https://fonts.googleapis.com/css2?family={quote_plus(family)}:wght@400",
		timeout=FONT_CHECK_TIMEOUT,
	).ok


def probe_google_fonts(families: list[str]) -> dict:
	"""One parallel sweep under ONE wall-clock budget: the slowest a reference
	read can stall on fonts is FONT_PROBE_BUDGET, not one timeout per family.
	Returns {family: exists} only for families that answered in time."""
	import concurrent.futures

	results: dict = {}
	pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(families))
	futures = {pool.submit(google_font_exists, family): family for family in families}
	try:
		for future in concurrent.futures.as_completed(futures, timeout=FONT_PROBE_BUDGET):
			try:
				results[futures[future]] = future.result()
			except Exception:
				pass
	except concurrent.futures.TimeoutError:
		pass
	finally:
		pool.shutdown(wait=False, cancel_futures=True)
	return results


# CSS keywords that resolve in every browser — never worth probing as font names.
GENERIC_FAMILIES = {
	"serif",
	"sans-serif",
	"monospace",
	"cursive",
	"fantasy",
	"system-ui",
	"ui-sans-serif",
	"ui-serif",
	"ui-monospace",
	"inherit",
	"initial",
}

# Browser/OS-native families: not on Google Fonts, yet they render fine — a
# probe would brand them missing and push generation to replace them.
WEB_SAFE_FAMILIES = {
	"arial",
	"arial black",
	"helvetica",
	"helvetica neue",
	"georgia",
	"times",
	"times new roman",
	"courier",
	"courier new",
	"verdana",
	"tahoma",
	"trebuchet ms",
	"impact",
	"palatino",
	"palatino linotype",
	"garamond",
	"comic sans ms",
	"segoe ui",
	"lucida console",
	"lucida sans",
	"lucida sans unicode",
	"menlo",
	"monaco",
	"consolas",
	"avenir",
	"avenir next",
	"futura",
	"gill sans",
	"optima",
	"baskerville",
	"didot",
	"american typewriter",
}


def primary_family(value: str) -> str:
	"""'Inter, sans-serif' names the font 'Inter' — never probe the stack as one name."""
	return value.split(",")[0].strip().strip("'\"")


def unavailable_fonts(root: dict) -> list[str]:
	"""Families that will NOT render here: no User Font record, not on Google Fonts."""
	families = set()
	for block, _depth in walk_blocks(root):
		value = (block.get("baseStyles") or {}).get("fontFamily")
		if not value or value.startswith("var("):
			continue
		family = primary_family(value)
		if family and family.lower() not in GENERIC_FAMILIES and family.lower() not in WEB_SAFE_FAMILIES:
			families.add(family)
	if not families:
		return []
	from builder.builder.doctype.user_font.user_font import get_all_user_fonts

	user_fonts = {font.font_name for font in get_all_user_fonts()}
	missing, unknown = [], []
	for family in sorted(families - user_fonts)[:FONT_PROBE_LIMIT]:
		cached = frappe.cache().get_value(f"google_font_exists:{family}")
		if cached is None:
			unknown.append(family)
		elif cached == "0":
			missing.append(family)
	if unknown:
		results = probe_google_fonts(unknown)
		# Negatives count (and cache) only when the WHOLE sweep answered: on a
		# flaky network, or behind a proxy that 4xxs everything, a partial sweep's
		# negatives must not drive font replacement — now or on a later read.
		# Positives are safe evidence in any sweep and always cache.
		complete = len(results) == len(unknown)
		for family, exists in results.items():
			if exists or complete:
				frappe.cache().set_value(
					f"google_font_exists:{family}", "1" if exists else "0", expires_in_sec=86400
				)
		if complete:
			missing.extend(family for family, exists in results.items() if not exists)
	return sorted(missing)


def font_warning(root: dict) -> str:
	missing = unavailable_fonts(root)
	if not missing:
		return ""
	return (
		"FONT AVAILABILITY: "
		+ ", ".join(f"'{family}'" for family in missing)
		+ " does NOT resolve on this site — no User Font record here and not a Google Fonts "
		"family, so text set in it abandons the page's Inter default and falls back to the "
		"browser's own Times-like serif (the reference itself renders broken on this site). "
		"Never copy the name as-is: use the "
		"closest family that IS available (a real Google Fonts family, or an installed User "
		"Font), and tell the user this site is missing the font asset the reference names."
	)


def render_scripts(page_id: str) -> str:
	"""A reference page's look can live in its attached CSS as much as its blocks."""
	from builder.ai.agent.tools.scripts import page_scripts

	parts = []
	for script in page_scripts(page_id):
		body = script["script"] or ""
		if len(body) > SCRIPT_LIMIT:
			body = body[:SCRIPT_LIMIT] + "\n… (truncated)"
		parts.append(f"--- {script['script_type']} script '{script['script_name']}':\n{body}")
	if not parts:
		return ""
	return (
		"Attached page scripts — these often CARRY the behaviour of the page's components "
		"(a sidebar's expand, a nav's toggle). Embedding a component and attaching its "
		"companion scripts are ONE action, not optional polish: without them the chrome is "
		"dead (no hover-expand, no mobile toggle), and styling the instance to LOOK right "
		"statically does not replace the behaviour. Reuse by ATTACHING the same doc: "
		"attach_page_script with the exact script name below keeps it SHARED, so one later "
		"edit rethemes every page using it. Only when a script also does work unrelated to "
		"the page you're building (sections it doesn't have, other-page logic) copy just "
		"the relevant part into a new set_page_script instead. Never write your own "
		"replacement for behaviour you can attach, and never skip them:\n" + "\n".join(parts)
	)


def describe_read_page(ctx, args: dict) -> tuple[str, str]:
	"""Names the block or page read: "Read block: Hero", "Read page: About". It resolves
	the page as run_read_page does, so a route or a title names the same page."""
	if ref := args.get("ref"):
		tree = getattr(ctx.workspace, "tree", None)
		block = tree.resolve(ref) if tree else None
		name = block_label(block) if block else ref
		return f"Reading block: {name}", f"Read block: {name}"
	page_id, _ = resolve_page_reference(args.get("page_id") or ctx.workspace.page_id or "")
	if not page_id:
		return "Reading another page", "Read another page"
	if page_id == ctx.workspace.page_id:
		return "Reading the page", "Read the page"
	title = frappe.db.get_value("Builder Page", page_id, "page_title") or page_id
	return f"Reading page: {title}", f"Read page: {title}"


read_page = Tool(
	name="read_page",
	on_page=True,
	reads_only=True,
	describe=describe_read_page,
	side="server",
	handler=run_read_page,
	description=(
		"Read a page as markup. No arguments: the OPEN page as it is now, with its attached "
		"scripts (it already came with the request; re-read after big changes or for a large "
		"page's outline). `ref`: one open-page block and its subtree, and with "
		"show_image the picture itself (and its dark-mode version): look before you describe, "
		"judge, recreate or vary an existing image, never work from its file name. `page_id`: "
		"ANOTHER page of this site as a read-only reference, with its design digest (fonts, "
		"colours, radii, section rhythm) and attached scripts. That is THE way to learn the site's design language: "
		"when the user names a reference page or wants this page to fit the site, read the "
		"reference FIRST and carry its exact values (font families, hexes, $token handles, "
		"section structure, its $sets) into your brief or edits."
	),
	mcp_description=(
		"Read a page as markup, with its attached scripts. Each block has an @ref that edit_page uses. "
		"Read the page again after large changes. `ref`: one block and its children, and with show_image "
		"its images (and their dark-mode versions) for you to see. Look at an image before you describe, "
		"judge or recreate it: never work from its file name. To learn the site's design, read its other "
		"pages before you build or restyle one, and use their exact values: fonts, colors, token handles,"
		" section structure and style sets."
	),
	parameters={
		"type": "object",
		"properties": {
			"page_id": {
				"type": "string",
				"description": (
					"Another page, named any way the user named it: its id ('page-f664795a'), "
					"its route, its title, or a pasted URL of this site."
				),
			},
			"ref": {"type": "string", "description": "An open-page block's @ref."},
			"show_image": {
				"type": "boolean",
				"description": "With ref: attach the block's images for you to see.",
			},
		},
	},
)

TOOLS = [read_page]
