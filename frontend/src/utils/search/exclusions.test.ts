// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { SearchDocument } from "./document";
import { Exclusions } from "./exclusions";
import { clone } from "./fields";
import { applyOpsToTree, buildOps, invertOp } from "./ops";
import { SearchQuery } from "./query";

const query = new SearchQuery("red");

const page = (innerHTML: string, color = "red", borderColor = "red"): BlockOptions => ({
	blockId: "root",
	element: "div",
	originalElement: "body",
	children: [
		{ blockId: "a", element: "p", innerHTML, baseStyles: { color, borderColor } },
		{ blockId: "b", element: "p", innerHTML: "red" },
	],
});

const index = (root: BlockOptions) => SearchDocument.fromJSON(root, { id: "page" }).search(query);

// the text a key's match covers, or where it is
function matchOf(results: ReturnType<typeof index>, key: string) {
	for (const { field, occurrences } of results.matches) {
		const occurrence = occurrences.find((candidate) => candidate.key === key);
		if (occurrence) return `${field.blockId}:${field.path.join(".")}@${occurrence.start}`;
	}
	return null;
}

const keysIn = (results: ReturnType<typeof index>, blockId: string, path: string) =>
	results.matches
		.filter(({ field }) => field.blockId === blockId && field.path.join(".") === path)
		.flatMap(({ occurrences }) => occurrences.map(({ key }) => key));

describe("Exclusions", () => {
	const root = page("red, red and red");
	const before = index(root);
	const [, second] = keysIn(before, "a", "innerHTML");
	const color = keysIn(before, "a", "baseStyles.color")[0];
	const excluded = new Exclusions().toggle([second, color], [before.document]);

	it("follow their matches through our own replace", () => {
		const replacePlan = buildOps(before, "blue", excluded.keys);
		const after = clone(root);
		applyOpsToTree(after, replacePlan.ops);
		const results = index(after);
		const carried = excluded
			.replaced(replacePlan.moves(replacePlan.ops), new Map([["page", replacePlan.ops]]))
			.carry([results]);

		expect(results.document.block("a")!.innerHTML().value).toBe("blue, red and blue");
		expect([...carried.keys].map((key) => matchOf(results, key))).toEqual([
			"a:innerHTML@6",
			"a:baseStyles.color@0",
		]);
		expect(carried.edited).toBe(false);
	});

	it("exclude every match of a field edited some other way", () => {
		const results = index(page("Now red, red and red"));
		const carried = excluded.carry([results]);

		expect(new Set(carried.keys)).toEqual(new Set([...keysIn(results, "a", "innerHTML"), color]));
		expect(carried.edited).toBe(true);
	});

	it("treat a field our replace wrote and something else changed again as edited", () => {
		const replacePlan = buildOps(before, "blue", excluded.keys);
		const results = index(page("blue, red and red, said someone else"));
		const carried = excluded
			.replaced(replacePlan.moves(replacePlan.ops), new Map([["page", replacePlan.ops]]))
			.carry([results]);

		expect(new Set(carried.keys)).toEqual(new Set([...keysIn(results, "a", "innerHTML"), color]));
		expect(carried.edited).toBe(true);
	});

	it("leave fields that didn't change alone", () => {
		const results = index(page("red, red and red", "red", "red red"));
		const carried = excluded.carry([results]);

		expect([...carried.keys].map((key) => matchOf(results, key))).toEqual([
			"a:innerHTML@5",
			"a:baseStyles.color@0",
		]);
		expect(carried.edited).toBe(false);
	});

	it("let go of a match an edit took away, and exclude it again when it comes back", () => {
		const results = index(page("red, red and red", "darkred"));
		const carried = excluded.carry([results]);
		const back = index(page("red, red and red"));
		const restored = carried.carry([back]);

		expect([...carried.keys].map((key) => matchOf(results, key))).toEqual(["a:innerHTML@5"]);
		expect(carried.edited).toBe(false);
		expect([...restored.keys].map((key) => matchOf(back, key))).toEqual([
			"a:innerHTML@5",
			"a:baseStyles.color@0",
		]);
		expect(restored.edited).toBe(true);
	});

	it("come back as they were when our replace is undone", () => {
		const replacePlan = buildOps(before, "blue", excluded.keys);
		const replaced = clone(root);
		applyOpsToTree(replaced, replacePlan.ops);
		const afterReplace = excluded
			.replaced(replacePlan.moves(replacePlan.ops), new Map([["page", replacePlan.ops]]))
			.carry([index(replaced)]);
		applyOpsToTree(replaced, replacePlan.ops.map(invertOp));

		// Undo restores the exclusions from before the replace, then the canvas is indexed again
		const results = index(replaced);
		const carried = excluded.carry([results]);
		expect(afterReplace).not.toBe(excluded);
		expect([...carried.keys].map((key) => matchOf(results, key))).toEqual([
			"a:innerHTML@5",
			"a:baseStyles.color@0",
		]);
		expect(carried.edited).toBe(false);
	});

	it("stay the same object while no document is indexed again", () => {
		expect(excluded.carry([before])).toBe(excluded);
	});

	it("forget the edit once nothing is excluded", () => {
		const results = index(page("Now red, red and red"));
		const carried = excluded.carry([results]);
		expect(carried.toggle([...carried.keys], [results.document]).edited).toBe(false);
	});
});

describe("Exclusions in a field that goes away and comes back", () => {
	const root = page("red, red and red");
	const before = index(root);
	const [, second] = keysIn(before, "a", "innerHTML");
	const excluded = new Exclusions().toggle([second], [before.document]);
	const allText = (results: ReturnType<typeof index>) => new Set(keysIn(results, "a", "innerHTML"));

	// the edit, then Mod+Z: each indexed in turn
	function editAndUndo(edited: BlockOptions) {
		const afterEdit = excluded.carry([index(edited)]);
		const restored = index(clone(root));
		return { afterEdit, restored, carried: afterEdit.carry([restored]) };
	}

	it("exclude all of a deleted block's matches when it is restored", () => {
		const deleted = clone(root);
		deleted.children!.shift();
		const { afterEdit, restored, carried } = editAndUndo(deleted);

		expect(afterEdit.size).toBe(0);
		expect(new Set(carried.keys)).toEqual(allText(restored));
		expect(carried.edited).toBe(true);
	});

	it("exclude all of a field's matches when its cleared text is restored", () => {
		const { restored, carried } = editAndUndo(page(""));

		expect(new Set(carried.keys)).toEqual(allText(restored));
		expect(carried.edited).toBe(true);
	});

	it("exclude a removed style value's match when it is restored", () => {
		const keys = [keysIn(before, "a", "baseStyles.color")[0]];
		const styleExcluded = new Exclusions().toggle(keys, [before.document]);
		const removed = clone(root);
		delete removed.children![0].baseStyles!.color;
		const restored = index(clone(root));
		const carried = styleExcluded.carry([index(removed)]).carry([restored]);

		expect([...carried.keys]).toEqual(keysIn(restored, "a", "baseStyles.color"));
		expect(carried.edited).toBe(true);
	});

	it("keep matches included by hand while the edited field doesn't change again", () => {
		const { restored, carried } = editAndUndo(page(""));
		const [first] = keysIn(restored, "a", "innerHTML");
		const included = carried.toggle([first], [restored.document]);
		const elsewhere = clone(root);
		elsewhere.children![1].innerHTML = "red again";
		const after = included.carry([index(elsewhere)]);

		expect(after.has(first)).toBe(false);
		expect(after.size).toBe(2);
		expect(after.edited).toBe(true);
	});

	it("leave a field alone once all of its matches are included by hand", () => {
		const { restored, carried } = editAndUndo(page(""));
		const included = carried.toggle(keysIn(restored, "a", "innerHTML"), [restored.document]);
		const retyped = included.carry([index(page("Now red, red and red"))]);

		expect(included.edited).toBe(false);
		expect(retyped.size).toBe(0);
	});
});

describe("Exclusions.edited", () => {
	const root = page("red, red and red");
	const before = index(root);
	const color = keysIn(before, "a", "baseStyles.color")[0];
	const [, second] = keysIn(before, "a", "innerHTML");

	it("is true only while a field edited elsewhere still holds exclusions", () => {
		const excluded = new Exclusions().toggle([second, color], [before.document]);
		const results = index(page("Now red, red and red"));
		const carried = excluded.carry([results]);
		const included = carried.toggle(keysIn(results, "a", "innerHTML"), [results.document]);

		expect(carried.edited).toBe(true);
		expect([...included.keys]).toEqual([color]);
		expect(included.edited).toBe(false);
	});
});

// blank text nodes, empty classes and keyless dynamic values aren't fields, but count towards the
// index in their neighbours' keys
describe("Exclusions in a field whose blank entries change", () => {
	const block = (data: Partial<BlockOptions>): BlockOptions => ({
		blockId: "root",
		element: "div",
		originalElement: "body",
		children: [{ blockId: "a", element: "div", ...data }],
	});
	const dynamicValues = (...keys: string[]) => ({
		dynamicValues: keys.map((key, i) => ({ key, property: `p${i}`, type: "attribute" as const })),
	});

	it.each([
		[
			"a blank text node is added",
			{ innerHTML: "<div>\n  <h2>red, red and red</h2>\n</div>" },
			1,
			{ innerHTML: "<div>\n  <hr>\n  <h2>red, red and red</h2>\n</div>" },
		],
		[
			"blank text nodes are removed",
			{ innerHTML: "\n<p>a red</p>\n<p>b red</p>" },
			0,
			{ innerHTML: "<p>a red</p><p>b red</p>" },
		],
		["an empty class is removed", { classes: ["", "Red", "red"] }, 0, { classes: ["Red", "red"] }],
		[
			"a keyless dynamic value is removed",
			dynamicValues("", "a.red", "b.red"),
			0,
			dynamicValues("a.red", "b.red"),
		],
	])("exclude all of its matches when %s", (_, data, nth, edited) => {
		const before = index(block(data));
		const excluded = new Exclusions().toggle([before.keys()[nth]], [before.document]);
		const after = index(block(edited));
		const carried = excluded.carry([after]);

		expect(new Set(carried.keys)).toEqual(new Set(after.keys()));
		expect(carried.edited).toBe(true);
	});
});
