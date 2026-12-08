// @vitest-environment jsdom
import type Block from "@/block";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { watch, watchEffect } from "vue";
import { SearchDocument } from "./document";
import { applyOpsToBlocks, buildOps } from "./ops";
import { SearchQuery, type QueryInput, type ReplacementInput } from "./query";

const components: Record<string, Block> = {};

vi.mock("@/stores/componentStore", () => ({
	default: () => ({
		loadComponent: vi.fn(),
		loadComponentVersion: vi.fn(),
		getComponentBlock: (name: string) => components[name],
		getComponentVersionBlock: () => null,
		getComponentName: (name: string) => name,
	}),
}));
vi.mock("@/stores/canvasStore", () => ({ default: () => ({ activeCanvas: null, editingMode: "page" }) }));
vi.mock("frappe-ui", () => ({ toast: { error: vi.fn() }, dialog: vi.fn(), FileUploadHandler: class {} }));

let getBlockInstance: typeof import("@/utils/helpers").getBlockInstance;

beforeEach(async () => {
	({ getBlockInstance } = await import("@/utils/helpers"));
});

function canvas(children: BlockOptions[]) {
	const root = getBlockInstance({ element: "div", originalElement: "body", children });
	const blocks = new Map<string, Block>();
	const index = (block: Block) => {
		blocks.set(block.blockId, block);
		block.children.forEach(index);
	};
	index(root);
	return { root, find: (blockId: string) => blocks.get(blockId) };
}

function replace(root: Block, query: QueryInput, replacement: ReplacementInput) {
	const results = SearchDocument.fromBlock(root, { id: "page" }).search(new SearchQuery(query));
	return buildOps(results, replacement);
}

describe("component instances", () => {
	let page: ReturnType<typeof canvas>;
	let instance: Block;

	beforeEach(() => {
		components.card = getBlockInstance({
			blockId: "card-root",
			element: "a",
			innerHTML: "Buy now",
			baseStyles: { color: "red", fontWeight: 600 },
			attributes: { href: "/buy" },
			classes: ["card"],
			dataKey: { key: "item.title", type: "key", property: "innerHTML" },
			dynamicValues: [{ key: "item.url", type: "attribute", property: "href" }],
		});
		page = canvas([
			{
				blockId: "instance",
				extendedFromComponent: "card",
				baseStyles: { padding: "4px" },
				classes: ["extra"],
			},
		]);
		instance = page.find("instance")!;
	});

	it("searches what the instance shows and marks what comes from the component", () => {
		const fields = SearchDocument.fromBlock(page.root)
			.fields()
			.filter((field) => field.blockId === "instance");
		const summary = fields.map(({ kind, path, value, inherited, readOnlyReason }) => ({
			kind,
			path: path.join("."),
			value,
			inherited: Boolean(inherited),
			readOnly: Boolean(readOnlyReason),
		}));
		expect(summary).toEqual([
			{ kind: "tag", path: "element", value: "a", inherited: true, readOnly: false },
			{ kind: "text", path: "innerHTML", value: "Buy now", inherited: true, readOnly: false },
			{ kind: "style", path: "baseStyles.color", value: "red", inherited: true, readOnly: false },
			{ kind: "style", path: "baseStyles.fontWeight", value: "600", inherited: true, readOnly: false },
			{ kind: "style", path: "baseStyles.padding", value: "4px", inherited: false, readOnly: false },
			{ kind: "attribute", path: "attributes.href", value: "/buy", inherited: true, readOnly: false },
			{ kind: "class", path: "classes", value: "card", inherited: true, readOnly: true },
			{ kind: "class", path: "classes", value: "extra", inherited: false, readOnly: false },
			{ kind: "data", path: "dataKey.key", value: "item.title", inherited: true, readOnly: false },
			{ kind: "data", path: "dynamicValues", value: "item.url", inherited: true, readOnly: false },
		]);
	});

	it("writes an inherited style as an override on the instance", () => {
		const { ops } = replace(page.root, "red", "blue");
		expect(ops).toEqual([
			{ blockId: "instance", path: ["baseStyles", "color"], old: undefined, new: "blue" },
		]);
		expect(applyOpsToBlocks(page.find, ops).applied).toEqual(ops);
		expect(instance.getStyles().color).toBe("blue");
		expect(components.card.baseStyles.color).toBe("red");
	});

	it("keeps an inherited numeric style numeric", () => {
		const { ops } = replace(page.root, "600", "700");
		applyOpsToBlocks(page.find, ops);
		expect(instance.baseStyles.fontWeight).toBe(700);
	});

	it("overrides inherited text on the instance", () => {
		applyOpsToBlocks(page.find, replace(page.root, "buy", "get").ops);
		expect(instance.innerHTML).toBe("Get now");
		expect(components.card.innerHTML).toBe("Buy now");
	});

	it("can't remove a class that comes from the component", () => {
		expect(replace(page.root, "card", "box").ops).toEqual([]);
		const { ops } = replace(page.root, "extra", "more");
		expect(ops).toEqual([{ blockId: "instance", path: ["classes"], old: ["extra"], new: ["more"] }]);
		applyOpsToBlocks(page.find, ops);
		expect(instance.getClasses()).toEqual(["card", "more"]);
	});

	it("overrides an inherited data key, keeping the component's binding type", () => {
		applyOpsToBlocks(page.find, replace(page.root, "title", "name").ops);
		expect(instance.getDataKey("key")).toBe("item.name");
		expect(instance.getDataKey("type")).toBe("key");
	});

	it("moves an excluded inherited dynamic value along when another one is overridden", () => {
		components.card.dynamicValues.push({ key: "item.image", type: "attribute", property: "src" });
		const results = SearchDocument.fromBlock(page.root, { id: "page" }).search(new SearchQuery("item"));
		const keys = results.keys("instance").filter((key) => key.includes("|dynamicValues|"));
		const [url, image] = keys;
		const replacePlan = buildOps(
			results,
			"post",
			new Set([url, ...results.keys().filter((key) => !keys.includes(key))]),
		);
		applyOpsToBlocks(page.find, replacePlan.ops);
		const moved = replacePlan.moves(replacePlan.ops).get(url);
		const after = SearchDocument.fromBlock(page.root, { id: "page" }).search(new SearchQuery("item"));
		const field = after.matches.find(({ occurrences }) =>
			occurrences.some(({ key }) => key === moved),
		)?.field;
		expect(image).not.toBe(url);
		expect(field?.value).toBe("item.url");
	});

	it("overrides an inherited dynamic value by adding it to the instance's list", () => {
		const { ops } = replace(page.root, "url", "link");
		expect(ops).toEqual([
			{
				blockId: "instance",
				path: ["dynamicValues"],
				old: [],
				new: [{ key: "item.link", type: "attribute", property: "href" }],
			},
		]);
		applyOpsToBlocks(page.find, ops);
		expect(instance.getDynamicValues()).toEqual([{ key: "item.link", type: "attribute", property: "href" }]);
	});
});

describe("live blocks", () => {
	it("re-renders through the reactive block", () => {
		const page = canvas([{ blockId: "a", element: "p", innerHTML: "Hello", baseStyles: { color: "red" } }]);
		const block = page.find("a")!;
		const seen: unknown[] = [];
		watch(
			() => [block.getStyles().color, block.getInnerHTML()],
			(value) => seen.push(value),
			{ flush: "sync" },
		);
		applyOpsToBlocks(page.find, replace(page.root, "red", "blue").ops);
		applyOpsToBlocks(page.find, replace(page.root, "hello", "bye").ops);
		expect(seen).toEqual([
			["blue", "Hello"],
			["blue", "Bye"],
		]);
	});

	it("reads raw data, so indexing doesn't subscribe to every value", () => {
		const page = canvas([{ blockId: "a", element: "p", innerHTML: "Hello", baseStyles: { color: "red" } }]);
		let runs = 0;
		const stop = watchEffect(
			() => {
				runs++;
				SearchDocument.fromBlock(page.root).search(new SearchQuery("red"));
			},
			{ flush: "sync" },
		);
		page.find("a")!.baseStyles.color = "green";
		page.find("a")!.setInnerHTML("Bye");
		stop();
		expect(runs).toBe(1);
	});

	it("checks ops against the values as searched, so an edit made since is a conflict", () => {
		const page = canvas([
			{ blockId: "a", element: "p", innerHTML: "Hello world", baseStyles: { color: "red" } },
		]);
		const document = SearchDocument.fromBlock(page.root, { id: "page" });
		document.fields();
		const block = page.find("a")!;
		block.setInnerHTML("Hello world and more");
		block.baseStyles.color = "darkred";
		const text = buildOps(document.search(new SearchQuery("hello")), "Hi");
		const style = buildOps(document.search(new SearchQuery("red")), "blue");
		const result = applyOpsToBlocks(page.find, [...text.ops, ...style.ops]);
		expect([result.applied.length, result.conflicts.length]).toEqual([0, 2]);
		expect([block.innerHTML, block.baseStyles.color]).toEqual(["Hello world and more", "darkred"]);
	});

	it("skips an op whose value changed since the search", () => {
		const page = canvas([{ blockId: "a", element: "p", baseStyles: { color: "red" } }]);
		const { ops } = replace(page.root, "red", "blue");
		page.find("a")!.baseStyles.color = "green";
		expect(applyOpsToBlocks(page.find, ops)).toEqual({ applied: [], conflicts: ops });
		expect(page.find("a")!.baseStyles.color).toBe("green");
	});

	it("never replaces the root's tag", () => {
		const page = canvas([]);
		expect(replace(page.root, "div", "main").ops).toEqual([]);
	});

	it("describes blocks the way the layers panel does", () => {
		const page = canvas([{ blockId: "a", element: "div", blockName: "Hero" }]);
		expect(SearchDocument.fromBlock(page.root).describeBlock("a")).toBe("Hero");
	});

	it("searches only the selected blocks when scoped", () => {
		const page = canvas([
			{
				blockId: "a",
				element: "p",
				innerHTML: "x",
				children: [{ blockId: "a1", element: "span", innerHTML: "x" }],
			},
			{ blockId: "b", element: "p", innerHTML: "x" },
		]);
		const results = SearchDocument.fromBlock(page.root, { scope: ["a"] }).search(new SearchQuery("x"));
		expect(results.blocks.map(({ blockId }) => blockId)).toEqual(["a", "a1"]);
	});
});
