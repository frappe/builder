// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { SearchDocument } from "./document";
import { SearchQuery } from "./query";
import { textNodes } from "./textNodes";

const page = (): BlockOptions => ({
	blockId: "root",
	element: "div",
	originalElement: "body",
	baseStyles: { padding: "16px" },
	children: [
		{
			blockId: "hero",
			blockName: "Hero",
			element: "section",
			baseStyles: { paddingTop: "16px", color: "red" },
			children: [{ blockId: "title", element: "h1", innerHTML: "Hero <b>title</b> hero" }],
		},
		{ blockId: "footer", element: "footer", attributes: { href: "/hero" } },
	],
});

describe("SearchDocument", () => {
	const document = SearchDocument.fromJSON(page(), { id: "home" });

	it("searches every block in tree order", () => {
		const results = document.search(new SearchQuery("hero"));
		expect(results.blocks.map(({ blockId, count }) => [blockId, count])).toEqual([
			["hero", 1],
			["title", 2],
			["footer", 1],
		]);
		expect(results.count).toBe(4);
	});

	it("restricts to the selected blocks and their descendants", () => {
		const scoped = SearchDocument.fromJSON(page(), { scope: ["hero"] });
		expect(scoped.blockIds).toEqual(["hero", "title"]);
	});

	it("filters by kind", () => {
		const results = document.search(new SearchQuery("hero"), { kinds: ["text"] });
		expect(results.count).toBe(2);
	});

	it("filters by a property substring or exact property names", () => {
		const query = new SearchQuery("16px");
		expect(document.search(query, { property: "PADDING" }).count).toBe(2);
		expect(document.search(query, { property: "top" }).count).toBe(1);
		expect(document.search(query, { properties: ["padding"] }).count).toBe(1);
	});

	it("keys every occurrence by its field and where it starts", () => {
		const results = document.search(new SearchQuery("hero"));
		expect(results.keys("title")).toEqual(["home|title|innerHTML|0|0", "home|title|innerHTML|2|1"]);
		expect(results.keys()).toHaveLength(4);
	});

	it("returns no matches for an invalid regex", () => {
		const query = new SearchQuery("[", { regex: true });
		expect(document.search(query).count).toBe(0);
		expect(query.error).toBeTruthy();
	});

	it("describes JSON blocks by layer name or tag", () => {
		expect(document.describeBlock("hero")).toBe("Hero");
		expect(document.describeBlock("footer")).toBe("footer");
	});

	it("previews no replacement for read-only matches", () => {
		const component = SearchDocument.fromJSON(page(), { readOnlyReason: "Open the component" });
		const results = component.search(new SearchQuery("hero"));
		expect(results.replacementText(results.matches[0], results.matches[0].occurrences[0], "x")).toBeNull();
	});
});

// realistic mix: containers with styles, text blocks, some with inline markup
function syntheticPage(blockCount: number): BlockOptions {
	const sections: BlockOptions[] = [];
	for (let i = 1; i < blockCount; i += 10) {
		const children = Array.from({ length: 9 }, (_, j) => ({
			blockId: `b${i + j + 1}`,
			element: j % 3 ? "p" : "a",
			innerHTML: j === 4 ? `<span>Lorem <b>ipsum</b> ${i}-${j}</span>` : `Lorem ipsum dolor ${i}-${j}`,
			baseStyles: { fontSize: "16px", color: "#333333", margin: "0 0 8px 0", fontWeight: 400 },
			tabletStyles: { fontSize: "14px" },
			attributes: j % 3 ? {} : { href: `/page-${i}` },
			classes: ["text", `item-${j}`],
		}));
		sections.push({
			blockId: `b${i}`,
			blockName: `Section ${i}`,
			element: "section",
			baseStyles: { display: "flex", padding: "24px 16px", gap: "8px", background: "var(--surface)" },
			mobileStyles: { padding: "12px" },
			children,
		});
	}
	return { blockId: "root", element: "div", originalElement: "body", children: sections };
}

function eachBlock(block: BlockOptions, visit: (block: BlockOptions) => void) {
	visit(block);
	(block.children || []).forEach((child) => eachBlock(child as BlockOptions, visit));
}

it("indexes and matches 2,000 blocks quickly", () => {
	const root = syntheticPage(2000);
	// jsdom's HTML parser is an order of magnitude slower than a browser's, so parse up front and time the engine
	eachBlock(root, (block) => textNodes(block.innerHTML || ""));
	const start = performance.now();
	const document = SearchDocument.fromJSON(root, { id: "perf" });
	const counts = [
		document.search(new SearchQuery("lorem")).count,
		document.search(new SearchQuery("16px")).count,
		document.search(new SearchQuery("item-\\d", { regex: true })).count,
		document.search(new SearchQuery({ token: "surface" })).count,
	];
	const elapsed = performance.now() - start;
	expect(document.blockIds.length).toBeGreaterThanOrEqual(2000);
	expect(counts).toEqual([1800, 2000, 1800, 200]);
	// a shared CI runner is slower and noisier; the budget there only catches a runaway
	expect(elapsed).toBeLessThan(process.env.CI ? 2000 : 200);
});
