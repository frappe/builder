// @vitest-environment jsdom
import { SearchQuery } from "@/utils/search";
import { describe, expect, it } from "vitest";
import { groupResults, limitGroups, positionOf } from "./searchGroups";
import { SearchSource } from "./searchSource";

const text = (blockId: string, innerHTML: string) => ({ blockId, element: "p", innerHTML });
const page = SearchSource.page({
	name: "home",
	title: "Home",
	root: {
		blockId: "root",
		element: "div",
		children: [text("a", "x x x"), text("b", "x x"), text("c", "x")],
	},
});
const groups = groupResults([{ source: page, results: page.document.search(new SearchQuery("x")) }]);
const [a, b, c] = groups[0].blocks;

function shown(start: number, end: number, collapsed: string[] = []) {
	const isCollapsed = (key: string) => collapsed.includes(key);
	const { visible, hiddenBefore, hiddenAfter } = limitGroups(groups, { start, end }, isCollapsed);
	const rows = visible.flatMap((group) =>
		group.blocks.map(({ block, rows }) => [block.blockId, rows.map((row) => block.rows.indexOf(row))]),
	);
	return { rows, hiddenBefore, hiddenAfter };
}

describe("limitGroups", () => {
	it("shows the rows in the window and counts the rest on either side", () => {
		expect(shown(0, 2)).toEqual({ rows: [["a", [0, 1]]], hiddenBefore: 0, hiddenAfter: 4 });
	});

	it("starts a window part way into a block", () => {
		expect(shown(2, 4)).toEqual({
			rows: [
				["a", [2]],
				["b", [0]],
			],
			hiddenBefore: 2,
			hiddenAfter: 2,
		});
	});

	it("counts a collapsed block as one place", () => {
		expect(shown(1, 3, [a.key])).toEqual({ rows: [["b", [0, 1]]], hiddenBefore: 1, hiddenAfter: 1 });
	});

	it("slides a window past the end back onto the last rows", () => {
		expect(shown(5, 7)).toEqual({
			rows: [
				["b", [1]],
				["c", [0]],
			],
			hiddenBefore: 4,
			hiddenAfter: 0,
		});
	});
});

describe("positionOf", () => {
	it("finds a row's place in the list, counting collapsed blocks as one", () => {
		expect(positionOf(groups, c.rows[0], () => false)).toBe(5);
		expect(positionOf(groups, c.rows[0], (key) => key === a.key)).toBe(3);
		expect(positionOf(groups, b.rows[1], () => false)).toBe(4);
	});
});
