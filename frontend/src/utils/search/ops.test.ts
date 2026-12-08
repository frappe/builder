// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { SearchDocument, type FieldFilter } from "./document";
import { applyOpsToTree, buildOps, invertOp, isWritablePath, type FieldOp } from "./ops";
import { SearchQuery, type QueryInput, type ReplacementInput, type SearchOptions } from "./query";

const tree = (children: BlockOptions[]): BlockOptions => ({
	blockId: "root",
	element: "div",
	originalElement: "body",
	children,
});

type PlanSettings = { options?: Partial<SearchOptions>; filter?: FieldFilter; exclude?: string[] };

function plan(
	root: BlockOptions,
	query: QueryInput,
	replacement: ReplacementInput,
	{ options = {}, filter = {}, exclude = [] }: PlanSettings = {},
) {
	const results = SearchDocument.fromJSON(root, { id: "page" }).search(
		new SearchQuery(query, options),
		filter,
	);
	const replacePlan = buildOps(results, replacement, new Set(exclude));
	return { results, replacePlan, ops: replacePlan.ops, replaced: replacePlan.replaced };
}

function replaceIn(
	root: BlockOptions,
	query: QueryInput,
	replacement: ReplacementInput,
	settings?: PlanSettings,
) {
	applyOpsToTree(root, plan(root, query, replacement, settings).ops);
}

describe("text", () => {
	it("rewrites only the targeted text node and keeps the markup", () => {
		const innerHTML = "<p class=sale>Sale <b>now</b></p><script>var sale = 1</script>";
		const { ops } = plan(tree([{ blockId: "a", innerHTML }]), "sale", "deal");
		expect(ops).toEqual([{ blockId: "a", path: ["innerHTML"], old: innerHTML, new: expect.any(String) }]);
		expect(ops[0].new).toMatch(/^<p class="sale">Deal <b>now<\/b><\/p><script>var sale = 1<\/script>$/);
	});

	it("folds several text nodes of a block into one op", () => {
		const root = tree([{ blockId: "a", innerHTML: "one <b>one</b> <i>one</i>" }]);
		const { ops, replaced } = plan(root, "one", "two");
		expect(ops).toHaveLength(1);
		expect(ops[0].new).toBe("two <b>two</b> <i>two</i>");
		expect(replaced).toBe(3);
	});

	it("replaces right to left so every occurrence lands, skipping excluded ones", () => {
		const root = tree([{ blockId: "a", innerHTML: "a-a-a" }]);
		const { results } = plan(root, "a", "bbb");
		const middle = results.matches[0].occurrences[1].key;
		expect(plan(root, "a", "bbb", { exclude: [middle] }).ops[0].new).toBe("bbb-a-bbb");
	});

	it("keeps $ literal in plain mode", () => {
		const root = tree([{ blockId: "a", innerHTML: "price" }]);
		expect(plan(root, "price", "$& $1", { options: { preserveCase: false } }).ops[0].new).toBe("$&amp; $1");
	});

	it("expands groups in regex mode", () => {
		const root = tree([{ blockId: "a", innerHTML: "2024-12" }]);
		expect(plan(root, "(\\d+)-(\\d+)", "$2/$1", { options: { regex: true } }).ops[0].new).toBe("12/2024");
	});

	it("matches decoded entities and re-encodes the result", () => {
		const root = tree([{ blockId: "a", innerHTML: "Fish &amp; chips" }]);
		expect(plan(root, "& chips", "& fries").ops[0].new).toBe("Fish &amp; fries");
	});

	it("inserts at an empty regex match, e.g. a prefix at ^", () => {
		const root = tree([{ blockId: "a", innerHTML: "Sale <b>now</b>" }]);
		expect(plan(root, "^", "» ", { options: { regex: true } }).ops[0].new).toBe("» Sale <b>» now</b>");
	});

	it("leaves HTML alone when parsing would move its template tags out of a table", () => {
		const innerHTML =
			"<h3>Price list</h3><table>{% for row in rows %}<tr><td>{{ row.name }}</td></tr>{% endfor %}</table>";
		const { results, ops } = plan(tree([{ blockId: "a", innerHTML }]), "Price list", "Prices");
		expect(results.count).toBe(1);
		expect(results.matches[0].field.readOnlyReason).toBeTruthy();
		expect(ops).toEqual([]);
	});

	it("still replaces in HTML whose template tags parse in place", () => {
		const innerHTML = "<ul>{% for i in items %}<li>{{ i }}</li>{% endfor %}</ul><p>Title</p>";
		const { ops } = plan(tree([{ blockId: "a", innerHTML }]), "Title", "Heading");
		expect(ops[0].new).toBe(innerHTML.replace("Title", "Heading"));
	});
});

describe("styles", () => {
	it("replaces whole CSS tokens only", () => {
		const root = tree([
			{ blockId: "a", baseStyles: { margin: "1px 11px 1px", border: "1px solid darkred" } },
		]);
		replaceIn(root, "1px", "2px");
		replaceIn(root, "red", "blue");
		expect(root.children![0].baseStyles).toEqual({ margin: "2px 11px 2px", border: "2px solid darkred" });
	});

	it("deletes the key when the replacement leaves it empty", () => {
		const root = tree([{ blockId: "a", baseStyles: { color: "red", margin: "0" } }]);
		const { ops } = plan(root, "red", "");
		expect(ops).toEqual([{ blockId: "a", path: ["baseStyles", "color"], old: "red", new: undefined }]);
		applyOpsToTree(root, ops);
		expect(root.children![0].baseStyles).toEqual({ margin: "0" });
	});

	it("keeps numeric values numeric", () => {
		const root = tree([{ blockId: "a", baseStyles: { fontWeight: 600, zIndex: 1 } }]);
		replaceIn(root, "600", "700");
		replaceIn(root, "1", "auto");
		expect(root.children![0].baseStyles).toEqual({ fontWeight: 700, zIndex: "auto" });
	});

	it("searches and writes each breakpoint and state separately", () => {
		const root = tree([
			{ blockId: "a", baseStyles: { color: "red" }, mobileStyles: { "hover:color": "red" } },
		]);
		replaceIn(root, "red", "blue", { filter: { property: "color" } });
		expect(root.children![0]).toMatchObject({
			baseStyles: { color: "blue" },
			mobileStyles: { "hover:color": "blue" },
		});
	});

	it("repoints a raw value to a token in styles only", () => {
		const root = tree([{ blockId: "a", innerHTML: "#ff0000", baseStyles: { color: "#FF0000" } }]);
		const { ops } = plan(root, "#ff0000", { token: "brand" });
		expect(ops).toEqual([
			{ blockId: "a", path: ["baseStyles", "color"], old: "#FF0000", new: "var(--brand)" },
		]);
	});

	it("repoints one token to another, fallback included", () => {
		const root = tree([
			{ blockId: "a", baseStyles: { boxShadow: "0 1px var(--old, #000)", color: "var(--older)" } },
		]);
		replaceIn(root, { token: "old" }, { token: "new" });
		expect(root.children![0].baseStyles).toEqual({ boxShadow: "0 1px var(--new)", color: "var(--older)" });
	});
});

describe("tags", () => {
	it("never replaces the root's tag", () => {
		const root = tree([{ blockId: "a", element: "div" }]);
		const { ops, results } = plan(root, "div", "section");
		expect(results.count).toBe(2);
		expect(ops).toEqual([{ blockId: "a", path: ["element"], old: "div", new: "section" }]);
	});

	it("skips a replacement that isn't a valid element name", () => {
		const root = tree([{ blockId: "a", element: "h1" }]);
		expect(plan(root, "h1", "not a tag").ops).toEqual([]);
		expect(plan(root, "h1", "1h").ops).toEqual([]);
	});

	it("lower-cases a valid tag", () => {
		const root = tree([{ blockId: "a", element: "h1" }]);
		expect(plan(root, "h1", "H2").ops[0].new).toBe("h2");
	});
});

describe("classes", () => {
	it("rewrites the class list and drops emptied classes", () => {
		const root = tree([{ blockId: "a", classes: ["btn", "btn-primary", "old"] }]);
		replaceIn(root, "old", "");
		replaceIn(root, "btn", "button");
		expect(root.children![0].classes).toEqual(["button", "btn-primary"]);
	});

	it("rewrites several classes of one block in one op", () => {
		const root = tree([{ blockId: "a", classes: ["x-1", "keep", "x-2"] }]);
		const { ops } = plan(root, "x-(\\d)", "y-$1", { options: { regex: true } });
		expect(ops).toEqual([
			{ blockId: "a", path: ["classes"], old: ["x-1", "keep", "x-2"], new: ["y-1", "keep", "y-2"] },
		]);
	});
});

describe("data and attributes", () => {
	it("renames a data key on identifier boundaries", () => {
		const root = tree([
			{
				blockId: "a",
				dataKey: { key: "item.title", type: "key", property: "innerHTML" },
				dynamicValues: [{ key: "item.subtitle", type: "attribute", property: "alt" }],
			},
		]);
		replaceIn(root, "title", "name");
		expect(root.children![0].dataKey.key).toBe("item.name");
		expect(root.children![0].dynamicValues[0].key).toBe("item.subtitle");
	});

	it("replaces inside dynamic values", () => {
		const root = tree([
			{ blockId: "a", dynamicValues: [{ key: "post.image", type: "attribute", property: "src" }] },
		]);
		const { ops } = plan(root, "post", "article");
		expect(ops).toEqual([
			{ blockId: "a", path: ["dynamicValues", 0, "key"], old: "post.image", new: "article.image" },
		]);
	});

	it("replaces attribute values, keeping numbers numeric", () => {
		const root = tree([{ blockId: "a", attributes: { href: "/old/page", tabindex: 1 } }]);
		replaceIn(root, "old", "new");
		replaceIn(root, "1", "2");
		expect(root.children![0].attributes).toEqual({ href: "/new/page", tabindex: 2 });
	});
});

describe("plan", () => {
	it("skips read-only documents", () => {
		const results = SearchDocument.fromJSON(tree([{ blockId: "a", innerHTML: "hi" }]), {
			readOnlyReason: "Open the component",
		}).search(new SearchQuery("hi"));
		const { ops, replaced } = buildOps(results, "bye");
		expect([ops, replaced]).toEqual([[], 0]);
	});

	it("counts replaced occurrences, in all or only in the ops that applied", () => {
		const root = tree([
			{ blockId: "a", innerHTML: "go go", blockName: "go" },
			{ blockId: "b", attributes: { title: "go" } },
		]);
		const { replacePlan, ops, replaced } = plan(root, "go", "stop");
		expect(replaced).toBe(4);
		expect(replacePlan.count(ops.filter((op) => op.path[0] === "innerHTML"))).toBe(2);
		expect(replacePlan.count([])).toBe(0);
	});

	it("drops ops that change nothing", () => {
		const root = tree([{ blockId: "a", innerHTML: "same" }]);
		expect(plan(root, "same", "same").ops).toEqual([]);
	});
});

describe("applyOpsToTree", () => {
	it("reports a conflict when the value changed since the search", () => {
		const root = tree([{ blockId: "a", baseStyles: { color: "red" } }]);
		const { ops } = plan(root, "red", "blue");
		root.children![0].baseStyles.color = "green";
		expect(applyOpsToTree(root, ops)).toEqual({ applied: [], conflicts: ops });
		expect(root.children![0].baseStyles.color).toBe("green");
	});

	it("reports a conflict for a missing block", () => {
		const op = { blockId: "gone", path: ["blockName"], old: "x", new: "y" };
		expect(applyOpsToTree(tree([]), [op]).conflicts).toEqual([op]);
	});

	it("treats absent, null and undefined old values alike", () => {
		const root = tree([{ blockId: "a", dataKey: null }]);
		const op = { blockId: "a", path: ["dataKey", "key"], old: null, new: "item.title" };
		expect(applyOpsToTree(root, [op]).applied).toEqual([op]);
		expect(root.children![0].dataKey).toEqual({ key: "item.title" });
	});

	it("survives a JSON round trip, where new: undefined disappears", () => {
		const root = tree([{ blockId: "a", baseStyles: { color: "red" } }]);
		const ops = JSON.parse(JSON.stringify(plan(root, "red", "").ops)) as FieldOp[];
		applyOpsToTree(root, ops);
		expect(root.children![0].baseStyles).toEqual({});
	});

	it("rejects paths outside a block's searchable data", () => {
		const root = tree([{ blockId: "a", baseStyles: {} }]);
		const ops = [
			{ blockId: "a", path: ["children"], old: undefined, new: [] },
			{ blockId: "a", path: ["baseStyles", "__proto__", "polluted"], old: undefined, new: true },
			{ blockId: "a", path: ["constructor", "prototype"], old: undefined, new: 1 },
			{ blockId: "a", path: "innerHTML" as unknown as string[], old: undefined, new: "x" },
		];
		expect(applyOpsToTree(root, ops).conflicts).toHaveLength(4);
		expect(({} as any).polluted).toBeUndefined();
	});

	it("validates paths", () => {
		expect(isWritablePath(["baseStyles", "color"])).toBe(true);
		expect(isWritablePath(["innerHTML"])).toBe(true);
		expect(isWritablePath(["dynamicValues", 0, "key"])).toBe(true);
		expect(isWritablePath(["dynamicValues"])).toBe(true);
		expect(isWritablePath(["dynamicValues", 0.5, "key"])).toBe(false);
		expect(isWritablePath(["dynamicValues", -1, "key"])).toBe(false);
		expect(isWritablePath(["baseStyles", "color", "nested"])).toBe(false);
		expect(isWritablePath(["baseStyles"])).toBe(false);
		expect(isWritablePath(["props", "x"])).toBe(false);
		expect(isWritablePath(["toString"])).toBe(false);
		expect(isWritablePath([])).toBe(false);
	});
});

// the panel's flow: replace some matches, carry the exclusions to the next search, then Replace all
class ReplaceSession {
	excluded = new Set<string>();

	constructor(
		private root: BlockOptions,
		private query: QueryInput,
		private replacement: ReplacementInput,
		private options: Partial<SearchOptions> = {},
	) {}

	results() {
		return SearchDocument.fromJSON(this.root, { id: "page" }).search(
			new SearchQuery(this.query, this.options),
		);
	}

	exclude(position: number) {
		this.excluded.add(this.results().keys()[position]);
	}

	// Replace on the rows at these positions: every other match is left alone
	replaceOnly(...positions: number[]) {
		const keys = this.results().keys();
		this.apply(new Set(keys.filter((_, position) => !positions.includes(position))));
	}

	replaceAll() {
		this.apply(this.excluded);
	}

	private apply(skipped: Set<string>) {
		const replacePlan = buildOps(this.results(), this.replacement, skipped);
		const moves = replacePlan.moves(applyOpsToTree(this.root, replacePlan.ops).applied);
		const moved = [...this.excluded].map((key) => (moves.has(key) ? moves.get(key) : key));
		this.excluded = new Set(moved.filter((key): key is string => Boolean(key)));
	}
}

describe("exclusions after a partial replace", () => {
	const block = (root: BlockOptions) => root.children![0];

	it("stay on the match they were set on", () => {
		const root = tree([{ blockId: "a", innerHTML: "cat cat cat" }]);
		const session = new ReplaceSession(root, "cat", "dog");
		session.exclude(1);
		session.replaceOnly(0);
		session.replaceAll();
		expect(block(root).innerHTML).toBe("dog cat dog");
	});

	it("survive a Replace all that leaves them out", () => {
		const root = tree([{ blockId: "a", innerHTML: "cat cat cat" }]);
		const session = new ReplaceSession(root, "cat", "dog");
		session.exclude(1);
		session.replaceAll();
		expect(block(root).innerHTML).toBe("dog cat dog");
		expect(session.results().keys()).toEqual([...session.excluded]);
	});

	it("follow their text node when an earlier one is emptied", () => {
		const root = tree([{ blockId: "a", innerHTML: "<p>Sale<br>Sale ends</p>" }]);
		const session = new ReplaceSession(root, "Sale", "");
		session.exclude(1);
		session.replaceOnly(0);
		session.replaceAll();
		expect(block(root).innerHTML).toBe("<p><br>Sale ends</p>");
	});

	it("follow their class when an earlier one is removed", () => {
		const root = tree([{ blockId: "a", classes: ["old-a", "old-b", "old-c"] }]);
		const session = new ReplaceSession(root, "old-\\w", "", { regex: true });
		session.exclude(2);
		session.replaceOnly(0);
		session.replaceAll();
		expect(block(root).classes).toEqual(["old-c"]);
	});

	it("aren't taken over by a replacement that matches again", () => {
		const root = tree([{ blockId: "a", innerHTML: "red red red" }]);
		const session = new ReplaceSession(root, "red", "reddish");
		session.exclude(1);
		session.replaceOnly(0);
		const [excluded] = session.excluded;
		const occurrence = session.results().matches[0].occurrences.find(({ key }) => key === excluded);
		expect(occurrence?.start).toBe("reddish ".length);
	});

	it("only move for the ops that applied", () => {
		const root = tree([{ blockId: "a", innerHTML: "cat cat" }]);
		const results = new ReplaceSession(root, "cat", "dog").results();
		const [first, second] = results.keys();
		const replacePlan = buildOps(results, "lion", new Set([second]));
		expect(replacePlan.moves(replacePlan.ops).get(second)).toBe("page|a|innerHTML|0|5");
		expect(replacePlan.moves([]).size).toBe(0);
		expect(first).toBe("page|a|innerHTML|0|0");
	});
});

describe("invertOp", () => {
	it("puts a replaced value back only while the field still holds the replacement", () => {
		const root = tree([{ blockId: "a", baseStyles: { color: "red" }, blockName: "Hero" }]);
		const { ops } = plan(root, "red", "blue");
		applyOpsToTree(root, ops);
		expect(applyOpsToTree(root, ops.map(invertOp)).applied).toHaveLength(1);
		expect(root.children![0].baseStyles.color).toBe("red");

		applyOpsToTree(root, ops);
		root.children![0].baseStyles.color = "green";
		expect(applyOpsToTree(root, ops.map(invertOp)).conflicts).toHaveLength(1);
		expect(root.children![0].baseStyles.color).toBe("green");
	});

	it("restores a deleted style", () => {
		const root = tree([{ blockId: "a", baseStyles: { color: "red" } }]);
		const { ops } = plan(root, "red", "");
		applyOpsToTree(root, ops);
		applyOpsToTree(root, ops.map(invertOp));
		expect(root.children![0].baseStyles).toEqual({ color: "red" });
	});
});
