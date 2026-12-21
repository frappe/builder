"""Data-layer tools — let the agent build DATA-DRIVEN pages.

Reads (list_doctypes / get_doctype_schema / query_records) are `side="server"`:
the loop runs them and feeds the result back so the model grounds its page data
scripts in the site's REAL schema instead of guessing. write_page_data_script is
also server-side (it edits one page — safe, reversible). Creating a doctype and
seeding sample data are hard to reverse, so they are `side="terminal"` and go
through the confirm-gate (builder/ai/agent/pending.py) — the user approves before
anything is written.
"""

import ast
import json
import logging
import re
import traceback
from typing import TYPE_CHECKING

import frappe
from frappe.utils.safe_exec import SERVER_SCRIPT_FILE_PREFIX

from builder.ai.agent import pending
from builder.ai.agent.pending import PendingAction
from builder.ai.agent.registry import Tool
from builder.ai.agent.tools.scripts import LIVE_NOTE
from builder.ai.public_files import publish_attachments
from builder.utils import refuse_unsafe_write

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext

logger = frappe.logger("builder.ai.agent.data")
logger.setLevel(logging.INFO)

STRUCTURAL_FIELDTYPES = {"Section Break", "Column Break", "Tab Break", "HTML"}


# --- reads (server, auto) -----------------------------------------------


def list_doctypes(ctx: "ToolContext", args: dict) -> str:
	filters: dict = {"istable": 0}
	if args.get("module"):
		filters["module"] = args["module"]
	if args.get("custom") is not None:
		filters["custom"] = 1 if args["custom"] else 0
	search = (args.get("search") or "").strip()
	if search:
		filters["name"] = ["like", f"%{search}%"]
	rows = frappe.get_all(
		"DocType",
		filters=filters,
		fields=["name", "module", "custom"],
		order_by="modified desc",
		limit=min(int(args.get("limit") or 40), 100),
	)
	return json.dumps([dict(r) for r in rows])


def get_doctype_schema(ctx: "ToolContext", args: dict) -> str:
	dt = (args.get("doctype") or "").strip()
	if not dt or not frappe.db.exists("DocType", dt):
		return json.dumps({"error": f"DocType '{dt}' not found"})
	meta = frappe.get_meta(dt)
	fields = [
		{"fieldname": f.fieldname, "label": f.label, "fieldtype": f.fieldtype, "options": f.options}
		for f in meta.fields
		if f.fieldtype not in STRUCTURAL_FIELDTYPES
	]
	return json.dumps({"doctype": dt, "fields": fields})


def query_records(ctx: "ToolContext", args: dict) -> str:
	dt = (args.get("doctype") or "").strip()
	if not dt or not frappe.db.exists("DocType", dt):
		return json.dumps({"error": f"DocType '{dt}' not found"})
	fields = args.get("fields") or ["name"]
	filters = args.get("filters") if isinstance(args.get("filters"), dict) else {}
	limit = min(int(args.get("limit") or 20), 100)
	start = max(int(args.get("start") or 0), 0)
	meta = frappe.get_meta(dt)
	# get_list drops an unknown field without an error, so Bob would read its absence as data
	columns = meta.get_valid_columns()
	if unknown := [field for field in fields if field.isidentifier() and field not in columns]:
		missing = ", ".join(f"'{field}'" for field in unknown)
		return json.dumps({"error": f"no field {missing} on {dt}. Its fields: {', '.join(columns)}"})
	try:
		# get_list, not get_all — reads answer with the session user's permissions.
		rows = frappe.get_list(dt, filters=filters, fields=fields, limit=limit + 1, start=start)
	except Exception as e:
		return json.dumps({"error": str(e)})
	records = [truncate_record(dt, meta, dict(r)) for r in rows[:limit]]
	if len(rows) <= limit:
		return json.dumps(records, default=str)
	return json.dumps(
		{
			"records": records,
			"next_start": start + limit,
			"more": "More records match. Pass start=next_start for the next page, or narrow with filters.",
		},
		default=str,
	)


def get_document(ctx: "ToolContext", args: dict) -> str:
	"""Read one document's current field values — including SINGLE settings doctypes
	(Website Settings, Builder Settings) where no name is needed. The generic reader:
	answer 'what is X' about any setting/record with this instead of a getter-per-field."""
	dt = (args.get("doctype") or "").strip()
	if not dt or not frappe.db.exists("DocType", dt):
		return json.dumps({"error": f"DocType '{dt}' not found"})
	if not frappe.has_permission(dt, "read"):
		return json.dumps({"error": f"You don't have permission to read {dt}"})
	meta = frappe.get_meta(dt)
	try:
		if meta.issingle:
			doc = frappe.get_cached_doc(dt)
		else:
			name = (args.get("name") or "").strip()
			if not name:
				return json.dumps(
					{"error": f"{dt} needs a 'name' — use list_doctypes / query_records to find one"}
				)
			if not frappe.db.exists(dt, name):
				return json.dumps({"error": f"{dt} '{name}' not found"})
			doc = frappe.get_doc(dt, name)
	except Exception as e:
		return json.dumps({"error": str(e)})
	# the DocType check above passes on any one readable record; this one is the record's own
	# (user permissions, owner-only rules, a controller's has_permission)
	if not doc.has_permission("read"):
		return json.dumps({"error": f"You don't have permission to read {dt} '{doc.name}'"})

	data = doc.as_dict()
	wanted = args.get("fields")
	if isinstance(wanted, list) and wanted:
		# A typo'd fieldname must say so — a silent null reads as "field is empty"
		# and the model moves on having learned nothing (a real empty field IS in
		# the dict, as None).
		data = {
			f: data.get(f) if f in data else f"<no field '{f}' on {dt} — see get_doctype_schema>"
			for f in wanted
		}
	else:
		# Drop internal fields and child tables so the read stays legible + cheap.
		data = {k: v for k, v in data.items() if not k.startswith("_") and not isinstance(v, list)}
	data = truncate_record(dt, meta, data, name=doc.name)
	# A component's design IS its block tree — render it readable instead of letting
	# the generic bound shred the raw JSON.
	if dt == "Builder Component" and data.get("block") and doc.get("block"):
		data["block"] = component_block_markup(doc.block)
	return frappe.as_json(data)


FIELD_CAP = 1000
CODE_FIELD_CAP = 8000


def truncate_record(dt: str, meta, data: dict, name: str | None = None) -> dict:
	"""A copy of a record with its long values cut short, so a read can't flood the
	model's context. A page's block tree is replaced by a pointer to read_page, since a
	cut-off tree is unparseable; code fields keep more because they are usually what was
	asked for."""
	pointer = (
		f"<a Builder Page block tree: read it with read_page('{name or data.get('name') or 'page'}'), "
		"or search many pages' blocks with run_python>"
	)
	block_fields = {"blocks", "draft_blocks"} if dt == "Builder Page" else set()
	code_fields = {f.fieldname for f in meta.fields if f.fieldtype == "Code"}
	return {
		k: pointer
		if k in block_fields and v
		else truncate(v, CODE_FIELD_CAP if k in code_fields else FIELD_CAP)
		for k, v in data.items()
	}


def truncate(value, cap: int):
	return value[:cap] + "…" if isinstance(value, str) and len(value) > cap else value


COMPONENT_MARKUP_LIMIT = 8000


def component_block_markup(raw: str) -> str:
	"""A component's tree in markup with FULL refs: they are the of() values its page
	instances show, so the two join without prefix matching."""
	from builder.ai import markup

	try:
		block = json.loads(raw)
	except (json.JSONDecodeError, TypeError):
		return "<unreadable block JSON>"
	if isinstance(block, list):
		block = block[0] if block else None
	if not isinstance(block, dict):
		return "<empty>"
	rendered = markup.dump_block(block, set_prefix=None)
	if len(rendered) > COMPONENT_MARKUP_LIMIT:
		rendered = rendered[:COMPONENT_MARKUP_LIMIT] + "\n… (truncated, a large component)"
	return rendered


# A data script POPULATES `data` — it must never mutate documents. A script that
# writes would run its mutation on EVERY page render (and is how a weaker model
# once smuggled "doc.published = 0; doc.save()" past the missing lifecycle tool).
DATA_SCRIPT_FORBIDDEN = (
	".save(",
	".insert(",
	".submit(",
	".delete(",
	"delete_doc",
	"set_value",
	"ignore_permissions",
)

# `data` is a frappe._dict: assigning data.items stores the key, but READING
# data.items returns the dict's built-in method (real attributes beat __getattr__)
# — "TypeError: 'builtin_function_or_method' object is not iterable" at render.
RESERVED_DATA_KEYS_RE = re.compile(r"\bdata\.(items|keys|values|get|update|copy|pop|clear|setdefault)\b")

# safe_exec has no __import__ — any import statement dies with ImportError at render.
IMPORT_RE = re.compile(r"^\s*(import|from)\s+\w", re.MULTILINE)

# With server scripts disabled, Builder runs data scripts through its own smaller
# namespace (builder.utils.get_safer_globals); these are the names it keeps.
PORTABLE_NAMES = (
	"frappe.db.get_all",
	"frappe.db.get_list",
	"frappe.db.count",
	"frappe.db.exists",
	"frappe.db.get_single_value",
	"frappe.get_doc",
	"frappe.get_cached_doc",
	"frappe.form_dict",
	"frappe.session",
	"frappe.make_get_request",
	"frappe._",
)
PORTABLE_HINT = (
	"frappe.db.get_all / get_list / count / exists / get_single_value, frappe.get_doc, "
	"frappe.form_dict and frappe.session.user; format dates and numbers in plain Python"
)


def missing_names(script: str) -> list[str]:
	"""Names the data script uses that this site's executor doesn't provide."""
	from frappe.utils.safe_exec import is_safe_exec_enabled

	if is_safe_exec_enabled():
		return []
	return sorted(name for name in frappe_names(script) if not is_portable(name))


def frappe_names(script: str) -> set[str]:
	"""Dotted `frappe.*` names the code uses; comments and strings don't count."""
	names = (dotted_name(node) for node in ast.walk(ast.parse(script)) if isinstance(node, ast.Attribute))
	return {name for name in names if name and name.startswith("frappe.")}


def dotted_name(node: ast.Attribute) -> str | None:
	parts = []
	while isinstance(node, ast.Attribute):
		parts.append(node.attr)
		node = node.value
	return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else None


def is_portable(name: str) -> bool:
	return any(
		name == allowed or name.startswith(f"{allowed}.") or allowed.startswith(f"{name}.")
		for allowed in PORTABLE_NAMES
	)


class ScriptError:
	"""A data script's exception as a traceback of the script's own frames. The sandbox compiles
	the script from a string, so its source lines come from the script, not linecache."""

	def __init__(self, error: Exception, script: str | None):
		self.error = error
		self.script = script or ""

	def __str__(self) -> str:
		frames = self.frames()
		trace = ["Traceback (most recent call last):", *frames] if frames else []
		return "\n".join([*trace, f"{type(self.error).__name__}: {self.error}"])

	def frames(self) -> list[str]:
		source = self.script.splitlines()
		return [
			f"  line {frame.lineno}: {source[frame.lineno - 1].strip()}"
			for frame in traceback.extract_tb(self.error.__traceback__)
			if frame.filename.startswith(SERVER_SCRIPT_FILE_PREFIX) and 0 < frame.lineno <= len(source)
		]


class DataScriptTrial:
	"""The data script run once before it goes live, the way a render runs it, with anything it
	wrote rolled back. A script that reads URL or query params may fail here only for lack of
	them, so its error is a warning, unless it is a NameError, which no request causes."""

	SAVEPOINT = "builder_ai_data_script_trial"

	def __init__(self, page_id: str, script: str, route_variables: dict | None = None):
		self.script = script
		self.route_variables = route_variables or {}
		self.error = self.run(page_id)

	def run(self, page_id: str) -> Exception | None:
		page = frappe.get_doc("Builder Page", page_id)
		page.page_data_script = self.script
		frappe.db.savepoint(self.SAVEPOINT)
		previous_form_dict = frappe.local.form_dict
		# asked as the editor's canvas asks (BuilderPage.get_page_data), apps give the page sample
		# data: a collection's post page gets its newest entry, not "No entry at this address"
		frappe.local.form_dict = frappe._dict(
			{**previous_form_dict, **self.route_variables, "method": "get_page_data"}
		)
		try:
			page._get_page_data()
		except Exception as error:
			return error
		finally:
			frappe.local.form_dict = previous_form_dict
			frappe.db.rollback(save_point=self.SAVEPOINT)
		return None

	@property
	def blocks_save(self) -> bool:
		return bool(self.error) and (isinstance(self.error, NameError) or not self.reads_request())

	def reads_request(self) -> bool:
		return any("form_dict" in name for name in frappe_names(self.script))

	def warning(self) -> str:
		if not self.error:
			return ""
		if self.route_variables:
			return (
				"\nA test run with the editor's preview values raised the error below: fix it, unless "
				f"those values name no record.\n{ScriptError(self.error, self.script)}"
			)
		return (
			"\nA test run without URL or query params raised the error below: expected if the page "
			f"always gets those params, otherwise fix it.\n{ScriptError(self.error, self.script)}"
		)


def write_page_data_script(ctx: "ToolContext", args: dict) -> str:
	"""Save the server-side Python that populates `data` for a page (e.g.
	`data.events = frappe.db.get_all("Event", ...)`). Runs sandboxed at render time;
	bind blocks/repeaters to the keys it sets. Another page's script waits for the user's OK."""
	from builder.ai.agent.tools.settings import emit_refetch, hold_page_fields, settings_page

	page_id, why = settings_page(ctx, args)
	if not page_id:
		return why
	script = args.get("script") or ""
	if problem := data_script_problem(script):
		return problem
	if page_id != ctx.workspace.page_id:
		# its attachments publish on the user's OK, with the script
		refuse_unsafe_write("Builder Page", page_id, {"page_data_script": script})
		trial = DataScriptTrial(page_id, script, ctx.workspace.get_route_variables(page_id))
		if trial.blocks_save:
			return trial_failure(trial, script)
		return hold_page_fields(ctx, page_id, {"page_data_script": script}) + trial.warning()
	# an attachment's address in the data (an image a binding shows) must be one guests can fetch
	script = publish_attachments(script)
	# set_value skips validate, so the hosting app is asked first (builder_content_problems),
	# before the test run executes the script at all
	refuse_unsafe_write("Builder Page", page_id, {"page_data_script": script})
	trial = DataScriptTrial(page_id, script, ctx.workspace.get_route_variables(page_id))
	if trial.blocks_save:
		return trial_failure(trial, script)
	ctx.workspace.ensure_revert_snapshot()
	frappe.db.set_value("Builder Page", page_id, "page_data_script", script)
	emit_refetch(ctx, "page_data")
	return f"Saved the page data script (runs server-side to populate `data`).{LIVE_NOTE}{trial.warning()}"


def data_script_problem(script: str) -> str | None:
	"""Why a data script would fail at render, or None."""
	if any(token in script for token in DATA_SCRIPT_FORBIDDEN):
		return (
			"FAILED: a page data script only READS data into `data` for bindings — it runs on "
			"every page render and must never save/insert/delete documents. For settings use "
			"the settings tools."
		)
	if match := RESERVED_DATA_KEYS_RE.search(script):
		return (
			f"FAILED: 'data.{match.group(1)}' is a reserved dict method name — reading it back "
			"returns the method, not your records, and the page errors at render "
			"(''builtin_function_or_method' is not iterable'). Use a descriptive key instead, "
			"e.g. data.products or data.merch_items."
		)
	try:
		ast.parse(script)
	except SyntaxError as e:
		return f"FAILED: the data script doesn't parse ({e.msg}, line {e.lineno}), so the page would fail to render."
	if IMPORT_RE.search(script):
		return (
			"FAILED: data scripts run sandboxed, where import statements fail at render. "
			f"Use what is already there: {PORTABLE_HINT}."
		)
	if missing := missing_names(script):
		return (
			f"FAILED: this site runs data scripts with server scripts disabled, where "
			f"{', '.join(missing)} don't exist, so the page would fail to render. Use "
			f"{PORTABLE_HINT}."
		)
	return None


def trial_failure(trial: "DataScriptTrial", script: str) -> str:
	return (
		"FAILED: a test run of this data script raised the error below. Nothing was saved, so "
		f"the page keeps its previous script.\n{ScriptError(trial.error, script)}"
	)


# --- writes (terminal, confirm-gated) -----------------------------------


def request_create_doctype(ctx: "ToolContext", args: dict) -> str | PendingAction:
	"""Returning a string DECLINES the proposal (no confirm card) and feeds the
	reason back to the model — e.g. proposing 'Event', a built-in Frappe doctype."""
	name = (args.get("name") or "").strip()
	fields = args.get("fields") or []
	if not name or not fields:
		return "DECLINED: a doctype proposal needs a name and at least one field."
	if frappe.db.exists("DocType", name):
		return (
			f"DECLINED: DocType '{name}' already EXISTS — do not create it. Either reuse it with its "
			f"REAL fieldnames (schema follows), or propose a different name (e.g. 'Community {name}').\n"
			f"{get_doctype_schema(ctx, {'doctype': name})}"
		)
	if not pending.can_create_doctypes():
		return pending.not_permitted("create DocTypes")
	summary = f"Create a new DocType '{name}' with {len(fields)} field(s)?"
	return PendingAction(summary, {"name": name, "fields": fields}, confirm="Create it")


def request_seed_sample_data(ctx: "ToolContext", args: dict) -> str | PendingAction:
	doctype = (args.get("doctype") or "").strip()
	rows = [r for r in (args.get("rows") or []) if isinstance(r, dict)]
	if not doctype or not frappe.db.exists("DocType", doctype):
		return f"DECLINED: DocType '{doctype}' does not exist — create it first (create_doctype)."
	if not rows:
		return "DECLINED: no rows to insert."
	if not frappe.has_permission(doctype, "create"):
		return pending.not_permitted(f"create {doctype} records")
	# Rows with made-up fieldnames would insert as empty records — bounce them back
	# with the real schema instead of putting a doomed proposal in front of the user.
	valid = {f.fieldname for f in frappe.get_meta(doctype).fields}
	unknown = sorted({key for row in rows for key in row} - valid)
	if unknown:
		return (
			f"DECLINED: '{doctype}' has no field(s) {unknown}. Re-map your rows to its real "
			f"fieldnames: {sorted(valid)}."
		)
	summary = f"Insert {len(rows)} sample record(s) into '{doctype}'?"
	return PendingAction(summary, {"doctype": doctype, "rows": rows}, confirm="Add records")


# --- schemas ------------------------------------------------------------

FIELD_SCHEMA = {
	"type": "object",
	"properties": {
		"fieldname": {"type": "string", "description": "snake_case field name."},
		"label": {"type": "string"},
		"fieldtype": {
			"type": "string",
			"description": "Frappe fieldtype: Data, Text, Small Text, Int, Float, Check, Date, Datetime, Select, Link, Attach Image, etc.",
		},
		"options": {
			"type": "string",
			"description": "For Link (target DocType) or Select (newline-separated choices).",
		},
	},
	"required": ["fieldname", "fieldtype"],
}

list_doctypes_tool = Tool(
	name="list_doctypes",
	reads_only=True,
	label=("Looking for existing data", "Looked for existing data"),
	skill="forms-and-data",
	side="server",
	description="List DocTypes in the site (the data model). Filter by module, custom-only, or a name search. Use this to discover what data already exists before building data-driven pages.",
	parameters={
		"type": "object",
		"properties": {
			"search": {"type": "string", "description": "Substring to match in the DocType name."},
			"module": {"type": "string"},
			"custom": {"type": "boolean", "description": "True = only user/custom DocTypes."},
			"limit": {"type": "integer"},
		},
		"required": [],
	},
	handler=list_doctypes,
)


def describe_get_doctype_schema(ctx, args: dict) -> tuple[str, str]:
	what = f"the {args['doctype']} fields" if args.get("doctype") else "the data fields"
	return f"Checking {what}", f"Checked {what}"


get_doctype_schema_tool = Tool(
	name="get_doctype_schema",
	reads_only=True,
	describe=describe_get_doctype_schema,
	skill="forms-and-data",
	side="server",
	description="Return a DocType's fields (name, type, options). Call before writing a page data script or seeding data so you use real field names.",
	parameters={
		"type": "object",
		"properties": {"doctype": {"type": "string"}},
		"required": ["doctype"],
	},
	handler=get_doctype_schema,
)

# The DocTypes the agent reads to understand the site. "Read Builder Token" means nothing to
# someone who asked for a ramen page. Any other DocType is the user's own data, where the
# name IS the friendly word (Event, Product), so it passes through.
BUILDER_DOCTYPE_LABELS = {
	"Builder Token": "the design tokens",
	"Builder Component": "the components",
	"Builder Page": "the pages",
	"Builder Client Script": "the page scripts",
	"Builder Settings": "the site settings",
	"Builder Variable": "the variables",
}


def readable_doctype(doctype: str | None) -> str:
	if not doctype:
		return "records"
	return BUILDER_DOCTYPE_LABELS.get(doctype) or f"{doctype} records"


def describe_record_read(ctx, args: dict) -> tuple[str, str]:
	what = readable_doctype(args.get("doctype"))
	return f"Reading {what}", f"Read {what}"


query_records_tool = Tool(
	name="query_records",
	reads_only=True,
	describe=describe_record_read,
	side="server",
	description=(
		"Fetch records from a DocType (like frappe.get_all) to see real data. Provide fields "
		"and optional filters. At most 100 records come back per call: when more match, the "
		"result says so with a next_start, so page on or narrow the filters before treating "
		"a list as the whole site. Long values come back cut short and page block trees as a "
		"pointer, so to search INSIDE many records' long fields (page blocks, component "
		"blocks, scripts) use run_python and return only the matches."
	),
	parameters={
		"type": "object",
		"properties": {
			"doctype": {"type": "string"},
			"fields": {"type": "array", "items": {"type": "string"}},
			"filters": {
				"type": "object",
				"description": (
					'Field→value filters, e.g. {"published": 1}, {"route": ["like", "%pricing%"]} '
					'or {"name": ["in", ["id-1", "id-2"]]}.'
				),
			},
			"limit": {"type": "integer"},
			"start": {"type": "integer", "description": "Skip this many records: a result's next_start."},
		},
		"required": ["doctype"],
	},
	handler=query_records,
)

get_document_tool = Tool(
	name="get_document",
	reads_only=True,
	describe=describe_record_read,
	side="server",
	description=(
		"Read the CURRENT values of any document or Single settings doctype — the generic way "
		"to answer 'what is X'. Examples: get_document('Website Settings') for the site home page "
		"and brand; get_document('Builder Settings') for global head/body/script HTML; "
		"get_document('Builder Page', <page_id>) for a page's route/SEO/settings; "
		"get_document('Builder Token', <name>) for a theme token's value. Omit 'name' for Single "
		"doctypes. Pass 'fields' to read only some. Discover doctypes/fields with list_doctypes / "
		"get_doctype_schema."
	),
	parameters={
		"type": "object",
		"properties": {
			"doctype": {"type": "string"},
			"name": {"type": "string", "description": "Document name; omit for Single doctypes."},
			"fields": {
				"type": "array",
				"items": {"type": "string"},
				"description": "Optional subset of fields.",
			},
		},
		"required": ["doctype"],
	},
	handler=get_document,
)

write_page_data_script_tool = Tool(
	name="write_page_data_script",
	label=("Connecting the page to data", "Connected the page to data"),
	skill="forms-and-data",
	side="server",
	description=(
		"Set the current page's server-side data script (Python). Use it to populate `data` "
		"for data-driven pages, e.g. `data.events = frappe.db.get_all('Event', "
		"fields=['title', 'starts_on'], filters={'published': 1})`, then bind blocks and "
		"repeaters to the keys you set. It runs sandboxed at render time with no imports, and "
		"is test-run before it saves: a script that fails is not saved. "
		"Write it with the names every site provides, including sites with server scripts "
		f"disabled: {PORTABLE_HINT}. frappe.db.get_all reads whatever the script asks for, "
		"whoever is viewing, so list explicit `fields`, filter to what the page publishes, and "
		"never query private records (users, form submissions); frappe.db.get_list answers "
		"with the visitor's own permissions. Fields are plain fieldnames; SQL functions in "
		"`fields` are dropped. On a dynamic route ('partners/<partner_id>') the URL params arrive as "
		"frappe.form_dict.<param>: data.partner = frappe.get_doc('Partner', "
		"frappe.form_dict.partner_id). Keys are descriptive names (data.products), never dict "
		"method names like data.items/keys/values/get, which shadow and break the render. "
		"Read-only: never save, insert or delete documents here. A page showing one record per URL "
		"(a collection's post page) titles each from here: data.title sets the tab and share "
		"title. On such a page apps' data is there already, e.g. data.builder_collections['entry']. "
		"Another page's script (`page`) waits for the user's OK on a card when your turn ends."
	),
	parameters={
		"type": "object",
		"properties": {
			"script": {"type": "string", "description": "The full Python data script."},
			"page": {
				"type": "string",
				"description": "Another page of this site (id, route or title). Leave out for the open page.",
			},
		},
		"required": ["script"],
	},
	handler=write_page_data_script,
)

create_doctype_tool = Tool(
	name="create_doctype",
	label=("Creating a place to store data", "Created a place to store data"),
	skill="forms-and-data",
	side="terminal",
	description=(
		"Propose a NEW DocType (custom, created at runtime) to hold structured site data — e.g. "
		"Event, Product, Team Member, Testimonial. Ends your turn and asks the user to confirm "
		"before anything is created. After it exists you can seed_sample_data and query it from a "
		"page data script. Prefer reusing an existing DocType (list_doctypes) when one fits."
	),
	parameters={
		"type": "object",
		"properties": {
			"name": {"type": "string", "description": "Human DocType name, e.g. 'Event'."},
			"fields": {"type": "array", "items": FIELD_SCHEMA},
		},
		"required": ["name", "fields"],
	},
	handler=pending.apply_create_doctype,
	needs_approval=request_create_doctype,
	available=pending.can_create_doctypes,
)

seed_sample_data_tool = Tool(
	name="seed_sample_data",
	label=("Adding sample records", "Added sample records"),
	skill="forms-and-data",
	side="terminal",
	description=(
		"Propose inserting sample records into a DocType so data-driven pages render with real "
		"content instead of empty states. Ends your turn and asks the user to confirm. Each row is "
		"an object of field→value matching the DocType's schema (call get_doctype_schema first)."
	),
	parameters={
		"type": "object",
		"properties": {
			"doctype": {"type": "string"},
			"rows": {"type": "array", "items": {"type": "object"}},
		},
		"required": ["doctype", "rows"],
	},
	handler=pending.apply_seed_sample_data,
	needs_approval=request_seed_sample_data,
)

TOOLS = [
	list_doctypes_tool,
	get_doctype_schema_tool,
	query_records_tool,
	get_document_tool,
	write_page_data_script_tool,
	create_doctype_tool,
	seed_sample_data_tool,
]
