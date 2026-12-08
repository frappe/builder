// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { SearchDocument, type FieldFilter } from "./document";
import { clone } from "./fields";
import { applyOpsToTree, buildOps } from "./ops";
import { buildOverview, type OverviewItem, type OverviewSectionId } from "./overview";
import { SearchQuery } from "./query";

const page: BlockOptions = {
	blockId: "root",
	element: "div",
	originalElement: "body",
	baseStyles: { backgroundColor: "var(--surface)", padding: "24px 16px" },
	children: [
		{
			blockId: "a",
			element: "a",
			attributes: { href: "/about" },
			classes: ["link"],
			baseStyles: {
				color: "#FF0000",
				borderColor: "red",
				boxShadow: "0 1px 2px rgba(0, 0, 0, 0.1)",
				fontFamily: "Inter",
				fontSize: "16px",
				margin: "0 auto",
			},
			tabletStyles: { color: "#ff0000", fontSize: "var(--text-sm)", borderRadius: "8px 8px / 0 0" },
			dataKey: { key: "item.title", type: "key", property: "innerHTML" },
		},
		{
			blockId: "img",
			element: "img",
			attributes: { src: "/files/hero.png", href: "/about" },
			baseStyles: { backgroundImage: "url('/files/bg.png')", gap: "16px", display: "none" },
		},
		{ blockId: "frame", element: "iframe", attributes: { src: "/embed" } },
	],
};

const document = SearchDocument.fromJSON(page, { id: "home" });
const tokens = [{ name: "surface", token_name: "Surface" }];
const overview = buildOverview([document], tokens);
const section = (id: OverviewSectionId) => overview.find((entry) => entry.id === id)?.items ?? [];
const values = (id: OverviewSectionId) => section(id).map(({ value, count }) => [value, count]);

describe("buildOverview", () => {
	it("lists sections in a fixed order, leaving out empty ones", () => {
		expect(overview.map(({ id }) => id)).toEqual([
			"tokens",
			"colors",
			"fonts",
			"fontSizes",
			"spacing",
			"radius",
			"links",
			"images",
			"classes",
			"tags",
			"dataKeys",
		]);
		expect(overview[0].label).toBe("Tokens");
	});

	it("resolves token references and flags missing tokens", () => {
		expect(section("tokens")).toEqual([
			expect.objectContaining({ value: "text-sm", display: "Missing token", missing: true }),
			expect.objectContaining({ value: "surface", display: "Surface", missing: false }),
		]);
		expect(section("tokens")[1].query).toEqual({ token: "surface" });
	});

	it("collects colour literals case-insensitively, and named colours only as a whole colour value", () => {
		expect(values("colors")).toEqual([
			["#FF0000", 2],
			["red", 1],
			["rgba(0, 0, 0, 0.1)", 1],
		]);
		expect(section("colors")[0]).toMatchObject({ swatch: "#FF0000", property: "color" });
	});

	it("collects fonts, font sizes, spacing parts and radius parts, skipping token references", () => {
		expect(values("fonts")).toEqual([["Inter", 1]]);
		expect(values("fontSizes")).toEqual([["16px", 1]]);
		expect(values("spacing")).toEqual([
			["16px", 2],
			["0", 1],
			["24px", 1],
			["auto", 1],
		]);
		expect(values("radius")).toEqual([
			["0", 2],
			["8px", 2],
		]);
	});

	it("collects links, and images from img src and CSS url()", () => {
		expect(values("links")).toEqual([["/about", 2]]);
		expect(values("images")).toEqual([
			["/files/bg.png", 1],
			["/files/hero.png", 1],
		]);
	});

	it("collects classes, tags and data keys", () => {
		expect(values("classes")).toEqual([["link", 1]]);
		expect(values("tags")).toEqual([
			["a", 1],
			["div", 1],
			["iframe", 1],
			["img", 1],
		]);
		expect(values("dataKeys")).toEqual([["item.title", 1]]);
	});

	it("gives each item a search restricted to its kind and properties", () => {
		const spacing = section("spacing").find((item) => item.value === "16px")!;
		expect(spacing.filter).toEqual({ kinds: ["style"], properties: ["padding", "gap"] });
		expect(document.search(new SearchQuery(spacing.query), spacing.filter).count).toBe(2);

		const token = section("tokens")[1];
		expect(document.search(new SearchQuery(token.query), token.filter).count).toBe(1);

		const link = section("links")[0];
		expect(link.filter).toEqual({ kinds: ["attribute"], properties: ["href"] });
		expect(document.search(new SearchQuery(link.query), link.filter).count).toBe(2);
	});

	it("keeps images found by their element when the kinds are filtered", () => {
		const filtered = buildOverview([document], [], { kinds: ["attribute"] });
		const images = filtered.find(({ id }) => id === "images")?.items.map(({ value }) => value);
		expect(images).toEqual(["/files/hero.png"]);
	});

	it("builds one inventory from several documents", () => {
		const other = SearchDocument.fromJSON(
			{ blockId: "root", element: "div", classes: ["link"] },
			{ id: "other" },
		);
		const combined = buildOverview([document, other]);
		expect(combined.find(({ id }) => id === "classes")?.items[0].count).toBe(2);
	});

	it("tells images by their own page's tag, where a duplicated page shares block ids", () => {
		const pageWith = (child: BlockOptions) => ({ blockId: "root", element: "div", children: [child] });
		const home = SearchDocument.fromJSON(
			pageWith({ blockId: "hero", element: "img", attributes: { src: "/files/hero.png" } }),
			{ id: "home" },
		);
		const copy = SearchDocument.fromJSON(
			pageWith({ blockId: "hero", element: "iframe", attributes: { src: "/embed" } }),
			{ id: "home-copy" },
		);
		const images = (documents: SearchDocument[]) =>
			buildOverview(documents)
				.find(({ id }) => id === "images")
				?.items.map(({ value }) => value);

		expect(images([home, copy])).toEqual(["/files/hero.png"]);
		expect(images([copy, home])).toEqual(["/files/hero.png"]);
	});
});

describe("clicking an item", () => {
	const varied = SearchDocument.fromJSON(
		{
			blockId: "root",
			element: "div",
			originalElement: "body",
			baseStyles: {
				padding: "8px",
				backgroundImage: "linear-gradient(90deg, #FFF 0%, rgba(0, 0, 0, 0.5) 100%), url('/files/a.png')",
			},
			children: [
				{ blockId: "a", element: "a", attributes: { href: "/" }, classes: ["btn"] },
				{ blockId: "b", element: "A", attributes: { href: "/about" }, classes: ["Btn"] },
				{ blockId: "c", element: "a", attributes: { href: "/about-us" }, classes: ["btn-primary"] },
				{
					blockId: "d",
					element: "a",
					attributes: { href: "/about/team" },
					customAttributes: { href: "/About" },
				},
				{
					blockId: "e",
					element: "p",
					blockName: "Card 8px",
					innerHTML: "Padding 8px, colour red",
					dataKey: { key: "title", type: "key", property: "innerHTML" },
					dynamicValues: [
						{ key: "item.title", type: "key", property: "innerHTML" },
						{ key: "item.subtitle", type: "attribute", property: "title" },
					],
					baseStyles: {
						fontFamily: "Inter",
						fontSize: "16px",
						padding: "calc(8px + 1vw)",
						margin: "8px auto !important",
						gap: "var(--space, 8px)",
						borderRadius: "8px 8px / 4px",
						color: "Red",
						boxShadow: "0 1px 2px rgba(0,0,0,0.1), inset 0 0 0 1px #fff",
						"hover:color": "#FF0000",
						__last_display: "flex",
					},
					tabletStyles: {
						fontFamily: "Inter, sans-serif",
						fontSize: "calc(16px + 1vw)",
						paddingTop: "8px",
						borderColor: "red",
					},
					mobileStyles: {
						fontFamily: "'Inter Tight', sans-serif",
						fontSize: "16PX",
						padding: "16PX 8px",
						color: "RED",
						outlineColor: "#ffffff",
					},
				},
				{
					blockId: "f",
					element: "img",
					attributes: { src: "/files/a.png" },
					baseStyles: {
						backgroundImage: 'url("/a.png"), url( /img/files/a.png )',
						borderColor: "var(--line, var(--surface, rgb(0, 0, 0)))",
						color: "var(--brand, #FF0000)",
						fontWeight: 600,
					},
				},
				{ blockId: "g", element: "video", attributes: { src: "/a.png" }, classes: ["btn", "media"] },
				{ blockId: "h", element: "iframe", attributes: { src: "/files/a.png" } },
				{
					blockId: "i",
					element: "section",
					baseStyles: { background: "url(/files/a.png) center / cover, #FFF", fontFamily: "inter" },
					dataKey: { key: "item.title", type: "key", property: "innerHTML" },
				},
			],
		},
		{ id: "varied" },
	);
	const other = SearchDocument.fromJSON(
		{
			blockId: "root",
			element: "div",
			classes: ["btn"],
			baseStyles: { padding: "8px 16px", color: "#fff", backgroundImage: "url('/a.png')" },
		},
		{ id: "other" },
	);

	// the search an overview click sets up: the item's query, options and filter, over every document
	const clickCount = (documents: SearchDocument[], item: OverviewItem) =>
		documents.reduce(
			(total, document) =>
				total + document.search(new SearchQuery(item.query, item.options), item.filter).count,
			0,
		);

	function expectParity(documents: SearchDocument[], filter: FieldFilter = {}) {
		const sections = buildOverview(documents, tokens, filter);
		expect(sections.length).toBeGreaterThan(0);
		for (const { id, items } of sections) {
			for (const item of items) {
				expect([id, item.value, clickCount(documents, item)]).toEqual([id, item.value, item.count]);
			}
		}
		return sections;
	}

	it("finds exactly the uses the overview counted, for every item", () => {
		const sections = expectParity([varied]);
		expect(sections.map(({ id }) => id)).toEqual([
			"tokens",
			"colors",
			"fonts",
			"fontSizes",
			"spacing",
			"radius",
			"links",
			"images",
			"classes",
			"tags",
			"dataKeys",
		]);
	});

	it("counts the same across several documents and under a filter", () => {
		expectParity([varied, other]);
		expectParity([varied, other], { property: "padding" });
		expectParity([varied], { kinds: ["attribute", "class"] });
	});

	it("counts a value inside calc() and token fallbacks, as its search finds it", () => {
		const spacing = buildOverview([varied]).find(({ id }) => id === "spacing")!.items;
		const eight = spacing.find((item) => item.value === "8px")!;
		// padding: 8px, calc(8px + 1vw), 8px auto, var(--space, 8px) is a token, padding-top: 8px, 16PX 8px
		expect(eight.count).toBe(5);
	});

	it("lists a url() whole, whatever it holds, as one item with the same img src", () => {
		const root: BlockOptions = {
			blockId: "root",
			element: "div",
			originalElement: "body",
			baseStyles: { backgroundImage: 'url("/files/hero (1).png")' },
			children: [
				{ blockId: "img", element: "img", attributes: { src: "/files/hero (1).png" } },
				{
					blockId: "bg",
					element: "div",
					baseStyles: { background: "url('/files/a.png?v=2#top') center / cover, url(/files/b\\(2\\).png)" },
				},
				{
					blockId: "quoted",
					element: "div",
					baseStyles: { backgroundImage: 'url("/files/say \\"hi\\".png")' },
				},
			],
		};
		const urls = SearchDocument.fromJSON(root, { id: "urls" });
		const images = expectParity([urls]).find(({ id }) => id === "images")!.items;
		expect(Object.fromEntries(images.map(({ value, count }) => [value, count]))).toEqual({
			"/files/hero (1).png": 2,
			"/files/a.png?v=2#top": 1,
			"/files/b\\(2\\).png": 1,
			'/files/say \\"hi\\".png': 1,
		});

		const hero = images.find(({ value }) => value === "/files/hero (1).png")!;
		const results = urls.search(new SearchQuery(hero.query, hero.options), hero.filter);
		const replaced = clone(root);
		applyOpsToTree(replaced, buildOps(results, "/files/new.png").ops);
		expect(replaced.baseStyles!.backgroundImage).toBe('url("/files/new.png")');
		expect(replaced.children![0].attributes!.src).toBe("/files/new.png");
	});

	it("counts an image only where its whole URL is used, not a longer path ending with it", () => {
		const images = buildOverview([varied]).find(({ id }) => id === "images")!.items;
		const counts = Object.fromEntries(images.map(({ value, count }) => [value, count]));
		// /files/a.png: the root's url(), the img, the iframe's src (the same search), the section's url()
		expect(counts).toEqual({ "/files/a.png": 4, "/a.png": 2, "/img/files/a.png": 1 });
	});
});

// a heavy page: every link and image distinct, 80 colours, 300 classes, shorthands, calc() and token fallbacks
function heavyPage(blockCount: number): BlockOptions {
	const children: BlockOptions[] = Array.from({ length: blockCount }, (_, i) => ({
		blockId: `b${i}`,
		element: ["div", "p", "a", "img", "section"][i % 5],
		blockName: `Block ${i}`,
		attributes: i % 5 === 2 ? { href: `/page-${i}` } : i % 5 === 3 ? { src: `/files/${i}.png` } : {},
		classes: [`item-${i % 300}`, "text"],
		dataKey: i % 7 ? undefined : { key: `item.field${i % 40}`, type: "key", property: "innerHTML" },
		baseStyles: {
			padding: `${i % 24}px ${i % 16}px`,
			margin: i % 3 ? "0 auto" : `calc(${i % 12}px + 1vw)`,
			color: `#${((i % 80) * 2654435761).toString(16).slice(-6).padStart(6, "0")}`,
			backgroundImage: i % 4 ? undefined : `url('/files/bg/${i % 200}.png'), linear-gradient(#fff, #000)`,
			boxShadow: "0 1px 2px rgba(0, 0, 0, 0.1)",
			borderRadius: `${i % 10}px`,
			fontFamily: i % 2 ? "Inter" : "Inter, sans-serif",
			fontSize: `${12 + (i % 20)}px`,
			gap: `var(--space-${i % 8}, 8px)`,
		},
		tabletStyles: { padding: `${i % 12}px`, fontSize: "14px" },
	}));
	return { blockId: "root", element: "div", originalElement: "body", children };
}

it("builds the overview of 2,000 blocks quickly", () => {
	const heavy = SearchDocument.fromJSON(heavyPage(2000), { id: "perf" });
	// indexed outside the timing, as the panel indexes once per canvas change
	heavy.fields();
	const timings = Array.from({ length: 3 }, () => {
		const start = performance.now();
		const sections = buildOverview([heavy], tokens);
		const elapsed = performance.now() - start;
		expect(sections.find(({ id }) => id === "links")!.items).toHaveLength(400);
		return elapsed;
	});
	// the best of three, so a garbage collection doesn't decide it; a shared CI runner is slower and
	// noisier, and the budget there only catches a runaway
	expect(Math.min(...timings)).toBeLessThan(process.env.CI ? 500 : 50);
});
