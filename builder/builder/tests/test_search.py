import json
from itertools import pairwise
from unittest.mock import call, patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai import locks
from builder.search import get_search_documents, replace_in_pages, undo_replace

SNAPSHOT_TYPE = "Search Replace"


def block(block_id: str, **fields) -> dict:
	return {"blockId": block_id, "element": "div", "children": [], **fields}


def make_page(*children: dict, published: bool = False) -> str:
	root = {"blockId": "root", "element": "div", "originalElement": "body", "children": list(children)}
	field = "blocks" if published else "draft_blocks"
	page = {"doctype": "Builder Page", "page_title": "Search test", field: json.dumps([root])}
	return frappe.get_doc(page).insert().name


def stored_root(page: str) -> dict:
	draft, published = frappe.db.get_value("Builder Page", page, ["draft_blocks", "blocks"])
	return json.loads(draft or published)[0]


def stored_block(page: str, block_id: str) -> dict:
	return next(b for b in stored_root(page)["children"] if b["blockId"] == block_id)


def op(block_id: str, path: list, old, new) -> dict:
	return {"blockId": block_id, "path": path, "old": old, "new": new}


def snapshot_count(page: str) -> int:
	filters = {"reference_name": page, "snapshot_type": SNAPSHOT_TYPE}
	return frappe.db.count("Builder Snapshot", filters)


def inverse(*ops: dict) -> list[dict]:
	"""What the panel's Undo sends: the ops that landed, old and new swapped."""
	return [{**o, "old": o["new"], "new": o["old"]} for o in ops]


def keep_commits_in_the_test(test: IntegrationTestCase) -> None:
	"""Each page commits on its own; patched out so the class rollback removes what the tests write."""
	commit = patch.object(frappe.db, "commit")
	commit.start()
	test.addCleanup(commit.stop)


def refuse_error_logs(test: IntegrationTestCase) -> None:
	"""Error Logs are written on a connection of their own, out of the class rollback's reach:
	logging is patched out, and a test that logs fails."""
	log_error = patch.object(frappe, "log_error")
	logged = log_error.start()
	test.addCleanup(log_error.stop)
	test.addCleanup(lambda: test.assertEqual(logged.call_args_list, []))


def events(publish, name: str) -> list:
	"""A patched publish_realtime's calls for one event; saving a doc publishes its own."""
	return [c for c in publish.call_args_list if c.args[0] == name]


def make_user(email: str, roles: list[str]) -> str:
	if not frappe.db.exists("User", email):
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "Search", "send_welcome_email": 0}
		)
		user.insert(ignore_permissions=True)
		user.add_roles(*roles)
	return email


class TestReplaceInPages(IntegrationTestCase):
	def setUp(self):
		keep_commits_in_the_test(self)
		refuse_error_logs(self)
		heading = block(
			"head",
			element="h1",
			innerHTML="Hello world",
			baseStyles={"color": "red", "fontSize": "16px"},
			classes=["btn", "primary"],
		)
		card = block(
			"card",
			dataKey={"key": "items", "property": "innerHTML", "type": "key"},
			dynamicValues=[
				{"key": "title", "property": "innerHTML", "type": "key"},
				{"key": "item.url", "property": "href", "type": "attribute"},
			],
		)
		self.page = make_page(heading, card)

	def replace(self, *ops: dict) -> dict:
		return replace_in_pages({self.page: list(ops)})[self.page]

	def test_a_match_lands_in_the_draft(self):
		result = self.replace(op("head", ["innerHTML"], "Hello world", "Hello there"))

		self.assertEqual(result, {"status": "changed", "applied": 1, "conflicts": 0, "applied_ops": [0]})
		self.assertEqual(snapshot_count(self.page), 1)
		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hello there")

	def test_a_value_changed_since_the_search_is_a_conflict(self):
		result = self.replace(op("head", ["innerHTML"], "Goodbye", "Hello there"))

		self.assertEqual(result, {"status": "unchanged", "applied": 0, "conflicts": 1, "applied_ops": []})
		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hello world")
		self.assertEqual(snapshot_count(self.page), 0)

	def test_an_unknown_block_is_a_conflict(self):
		result = self.replace(
			op("gone", ["innerHTML"], "Hello world", "Hi"),
			op("head", ["blockName"], None, "Heading"),
		)

		self.assertEqual((result["applied"], result["conflicts"], result["applied_ops"]), (1, 1, [1]))
		self.assertEqual(stored_block(self.page, "head")["blockName"], "Heading")

	def test_none_deletes_the_key(self):
		self.replace(op("head", ["baseStyles", "color"], "red", None))

		self.assertEqual(stored_block(self.page, "head")["baseStyles"], {"fontSize": "16px"})

	def test_classes_are_replaced_as_a_whole_list(self):
		self.replace(op("head", ["classes"], ["btn", "primary"], ["btn", "brand"]))

		self.assertEqual(stored_block(self.page, "head")["classes"], ["btn", "brand"])

	def test_a_binding_is_reached_by_its_index(self):
		self.replace(
			op("card", ["dynamicValues", 1, "key"], "item.url", "item.link"),
			op("card", ["dataKey", "key"], "items", "products"),
		)

		card = stored_block(self.page, "card")
		self.assertEqual([v["key"] for v in card["dynamicValues"]], ["title", "item.link"])
		self.assertEqual(card["dataKey"]["key"], "products")

	def test_paths_outside_the_searchable_fields_are_refused(self):
		paths = [
			["children", 0, "innerHTML"],
			["props", "label"],
			["baseStyles"],
			["baseStyles", "color", "x"],
			["baseStyles", "__proto__"],
			["dynamicValues", "1", "key"],
			["dynamicValues", True, "key"],
			[["innerHTML"]],
			"innerHTML",
			[],
		]
		for path in paths:
			with self.subTest(path=path), self.assertRaises(frappe.ValidationError):
				self.replace(op("head", ["innerHTML"], "Hello world", "Hi"), op("head", path, None, "x"))

		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hello world")

	def test_values_a_field_cannot_hold_are_refused(self):
		ops = [
			op("head", ["element"], "h1", "<script>"),
			op("root", ["element"], "div", "section"),
			op("head", ["classes"], ["btn", "primary"], "btn"),
			op("head", ["baseStyles", "color"], "red", {"value": "blue"}),
			{"path": ["innerHTML"], "old": "Hello world", "new": "Hi"},
			"not an op",
		]
		for bad in ops:
			with self.subTest(op=bad), self.assertRaises(frappe.ValidationError):
				self.replace(bad)

	def test_a_user_who_cannot_write_the_page_is_refused(self):
		user = make_user("search-replace-editor@example.com", ["Website Manager"])
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Builder Page", "for_value": make_page()}
		).insert(ignore_permissions=True)

		with self.set_user(user):
			result = self.replace(op("head", ["innerHTML"], "Hello world", "Hi"))

		self.assertEqual(result["status"], "forbidden")
		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hello world")

	def test_a_user_who_cannot_edit_pages_is_refused_outright(self):
		user = make_user("search-replace-visitor@example.com", [])

		with self.set_user(user), self.assertRaises(frappe.ValidationError):
			self.replace(op("head", ["innerHTML"], "Hello world", "Hi"))

	def test_snapshots_are_kept_to_the_last_ten(self):
		texts = ["Hello world"] + [f"Version {i}" for i in range(12)]
		for old, new in pairwise(texts):
			self.replace(op("head", ["innerHTML"], old, new))

		self.assertEqual(snapshot_count(self.page), 10)

	def test_the_draft_is_saved_with_a_new_modified(self):
		before = frappe.db.get_value("Builder Page", self.page, "modified")

		self.replace(op("head", ["innerHTML"], "Hello world", "Hi"))

		self.assertGreater(frappe.db.get_value("Builder Page", self.page, "modified"), before)

	def test_a_published_page_gets_a_draft(self):
		page = make_page(block("head", innerHTML="Live"), published=True)

		replace_in_pages({page: [op("head", ["innerHTML"], "Live", "Draft")]})

		draft, published = frappe.db.get_value("Builder Page", page, ["draft_blocks", "blocks"])
		self.assertEqual(json.loads(draft)[0]["children"][0]["innerHTML"], "Draft")
		self.assertEqual(json.loads(published)[0]["children"][0]["innerHTML"], "Live")

	def test_editors_of_the_page_hear_only_the_applied_ops(self):
		before = str(frappe.db.get_value("Builder Page", self.page, "modified"))
		applied = op("head", ["innerHTML"], "Hello world", "Hi")
		with patch("builder.search.frappe.publish_realtime") as publish:
			self.replace(applied, op("head", ["blockName"], "Stale", "x"))

		[event] = events(publish, "builder_page_ops")
		after = str(frappe.db.get_value("Builder Page", self.page, "modified"))
		payload = {"page": self.page, "ops": [applied], "modified_before": before, "modified_after": after}
		self.assertEqual(
			event,
			call("builder_page_ops", payload, doctype="Builder Page", docname=self.page, after_commit=True),
		)

	def test_each_page_commits_while_its_lock_is_held(self):
		lock_held = []
		frappe.db.commit.side_effect = lambda: lock_held.append(
			not locks.acquire(locks.page_key(self.page), 1)
		)

		self.replace(op("head", ["innerHTML"], "Hello world", "Hi"))

		self.assertEqual(lock_held, [True])

	def test_a_page_that_fails_leaves_the_others_changed(self):
		other = make_page(block("head", innerHTML="Hello world"))
		failing = min(self.page, other)
		passing = max(self.page, other)

		def notify(page, **payload):
			if page == failing:
				raise RuntimeError("socket gone")

		ops = [op("head", ["innerHTML"], "Hello world", "Hi")]
		with (
			patch("builder.search.notify_editors", side_effect=notify),
			patch("builder.search.frappe.log_error") as log_error,
		):
			result = replace_in_pages({failing: ops, passing: ops})

		self.assertEqual((result[failing]["status"], result[passing]["status"]), ("failed", "changed"))
		log_error.assert_called_once_with(
			f"Search and replace failed on {failing}",
			reference_doctype="Builder Page",
			reference_name=failing,
		)
		self.assertEqual(stored_block(failing, "head")["innerHTML"], "Hello world")
		self.assertEqual(snapshot_count(failing), 0)
		self.assertEqual(stored_block(passing, "head")["innerHTML"], "Hi")
		self.assertEqual(snapshot_count(passing), 1)

	def test_the_snapshot_keeps_component_pins_as_they_were(self):
		component = frappe.get_doc(
			{"doctype": "Builder Component", "component_name": "Pinned", "block": json.dumps(block("croot"))}
		).insert()
		instance = block("inst", extendedFromComponent=component.name, componentVersion="the-old-pin")
		page = make_page(instance, block("head", innerHTML="Hello world"))

		replace_in_pages({page: [op("head", ["innerHTML"], "Hello world", "Hi")]})

		data = frappe.db.get_value("Builder Snapshot", {"reference_name": page}, "data")
		snapshot_root = json.loads(json.loads(data)["draft_blocks"])[0]
		self.assertEqual(snapshot_root["children"][0]["componentVersion"], "the-old-pin")

	def test_a_page_another_task_is_editing_is_left_alone(self):
		with locks.guard(locks.page_key(self.page), 60):
			result = self.replace(op("head", ["innerHTML"], "Hello world", "Hi"))

		self.assertEqual(result["status"], "busy")
		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hello world")

	def test_standard_pages_are_left_alone_outside_developer_mode(self):
		frappe.db.set_value("Builder Page", self.page, "is_standard", 1)

		with patch.dict(frappe.conf, {"developer_mode": 0}):
			result = self.replace(op("head", ["innerHTML"], "Hello world", "Hi"))

		self.assertEqual(result["status"], "read_only")


class TestUndoReplace(IntegrationTestCase):
	def setUp(self):
		keep_commits_in_the_test(self)
		refuse_error_logs(self)
		heading = block("head", innerHTML="Hello world", baseStyles={"color": "red"})
		self.page = make_page(heading, block("card", blockName="Card"))
		self.ops = [
			op("head", ["innerHTML"], "Hello world", "Hi"),
			op("head", ["baseStyles", "color"], "red", "blue"),
		]
		replace_in_pages({self.page: self.ops})

	def undo(self, *ops: dict) -> dict:
		return undo_replace({self.page: inverse(*ops)})[self.page]

	def edit(self, block_id: str, **fields) -> None:
		root = stored_root(self.page)
		next(b for b in root["children"] if b["blockId"] == block_id).update(fields)
		frappe.db.set_value("Builder Page", self.page, "draft_blocks", json.dumps([root]))

	def test_undo_puts_back_only_what_the_replace_left_as_it_wrote(self):
		self.edit("head", baseStyles={"color": "green"})
		self.edit("card", blockName="Edited since")

		result = self.undo(*self.ops)

		self.assertEqual((result["status"], result["applied"], result["conflicts"]), ("changed", 1, 1))
		head = stored_block(self.page, "head")
		self.assertEqual((head["innerHTML"], head["baseStyles"]["color"]), ("Hello world", "green"))
		self.assertEqual(stored_block(self.page, "card")["blockName"], "Edited since")

	def test_undo_snapshots_the_page_first(self):
		self.undo(*self.ops)

		labels = frappe.get_all("Builder Snapshot", {"reference_name": self.page}, pluck="label")
		self.assertIn("Before undoing search and replace", labels)

	def test_undo_skips_an_op_it_cannot_take(self):
		bad = {"blockId": "head", "path": ["props", "x"], "old": "Hi", "new": "Hello world"}

		result = undo_replace({self.page: [bad, *inverse(self.ops[0])]})[self.page]

		self.assertEqual((result["status"], result["applied"]), ("changed", 1))
		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hello world")

	def test_undo_back_to_the_published_tree_leaves_no_draft(self):
		page = make_page(block("head", innerHTML="Live"), published=True)
		replaced = op("head", ["innerHTML"], "Live", "Draft")
		replace_in_pages({page: [replaced]})

		undo_replace({page: inverse(replaced)})

		self.assertIsNone(frappe.db.get_value("Builder Page", page, "draft_blocks"))

	def test_undo_tells_editors_with_ops(self):
		with patch("builder.search.frappe.publish_realtime") as publish:
			self.undo(*self.ops)

		[event] = events(publish, "builder_page_ops")
		self.assertEqual(event.args[1]["ops"], inverse(*self.ops))

	def test_a_user_who_cannot_write_the_page_cannot_undo(self):
		user = make_user("search-replace-editor@example.com", ["Website Manager"])
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Builder Page", "for_value": make_page()}
		).insert(ignore_permissions=True)

		with self.set_user(user):
			result = self.undo(*self.ops)

		self.assertEqual(result["status"], "forbidden")
		self.assertEqual(stored_block(self.page, "head")["innerHTML"], "Hi")


class TestSearchDocuments(IntegrationTestCase):
	def setUp(self):
		refuse_error_logs(self)
		self.term = f"needle{frappe.generate_hash(length=8)}"
		# oldest, so it is last in line for the limit
		broken = make_page(block("d"))
		frappe.db.set_value("Builder Page", broken, "draft_blocks", f"[{{ {self.term}", update_modified=False)
		self.first = make_page(block("a", innerHTML=f"First {self.term}"))
		self.second = make_page(block("b", baseStyles={"fontFamily": self.term}))
		make_page(block("c", innerHTML="Nothing here"))

	def page_names(self, **kwargs) -> set[str]:
		return {page["name"] for page in get_search_documents(**kwargs)["pages"]}

	def test_contains_narrows_to_pages_holding_the_text(self):
		self.assertEqual(self.page_names(contains=self.term), {self.first, self.second})

	def test_a_page_document_carries_its_root(self):
		page = next(p for p in get_search_documents(contains=self.term)["pages"] if p["name"] == self.first)

		self.assertEqual(page["root"]["children"][0]["innerHTML"], f"First {self.term}")
		self.assertEqual(page["title"], "Search test")

	def test_the_open_page_is_left_out(self):
		self.assertEqual(self.page_names(contains=self.term, exclude_page=self.first), {self.second})

	def test_a_cut_list_says_so(self):
		cut = get_search_documents(contains=self.term, limit=1)
		whole = get_search_documents(contains=self.term, limit=3)

		self.assertEqual((len(cut["pages"]), cut["truncated"]), (1, True))
		self.assertEqual((len(whole["pages"]), whole["truncated"]), (2, False))

	def test_like_wildcards_in_the_text_are_literal(self):
		underscored = make_page(block("e", innerHTML=f"{self.term}_x"))
		make_page(block("f", innerHTML=f"{self.term}Zx"))

		self.assertEqual(self.page_names(contains=f"{self.term}_x"), {underscored})
		self.assertEqual(self.page_names(contains=f"{self.term}%"), set())

	def test_only_pages_the_user_can_read_are_returned(self):
		user = make_user("search-reader@example.com", ["Website Manager"])
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Builder Page", "for_value": self.first}
		).insert(ignore_permissions=True)

		with self.set_user(user):
			self.assertEqual(self.page_names(contains=self.term), {self.first})

	def test_components_are_searched_too(self):
		component = frappe.get_doc(
			{
				"doctype": "Builder Component",
				"component_name": "Search Card",
				"block": json.dumps(block("root", innerHTML=self.term)),
			}
		).insert()

		components = get_search_documents(contains=self.term)["components"]

		self.assertEqual([(c["name"], c["title"]) for c in components], [(component.name, "Search Card")])
		self.assertEqual(components[0]["root"]["innerHTML"], self.term)
