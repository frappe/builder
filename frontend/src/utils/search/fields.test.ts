// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { BlockFields, JsonBlockSource, type SearchField } from "./fields";
import { reordersText, rewriteTextNodes, textNodes } from "./textNodes";

const fieldsOf = (block: BlockOptions, readOnlyReason?: string) =>
	new BlockFields(new JsonBlockSource(block), readOnlyReason).fields();

const ofKind = (fields: SearchField[], kind: SearchField["kind"]) =>
	fields.filter((field) => field.kind === kind);

describe("text fields", () => {
	it("has one field per visible text node, skipping script, style and blank nodes", () => {
		const fields = fieldsOf({
			blockId: "b",
			innerHTML: "<p>Hello <b>world</b></p>\n<script>let hello = 1</script><style>.hello{}</style><i>bye</i>",
		});
		expect(ofKind(fields, "text")).toEqual([
			{ blockId: "b", kind: "text", path: ["innerHTML"], value: "Hello ", label: "", index: 0 },
			{ blockId: "b", kind: "text", path: ["innerHTML"], value: "world", label: "", index: 1 },
			{ blockId: "b", kind: "text", path: ["innerHTML"], value: "bye", label: "", index: 3 },
		]);
	});

	it("decodes entities into the searched text", () => {
		const [field] = ofKind(fieldsOf({ blockId: "b", innerHTML: "Fish &amp; chips" }), "text");
		expect(field.value).toBe("Fish & chips");
	});

	it("treats markup-free text as a single node", () => {
		expect(textNodes("Just text")).toEqual(["Just text"]);
		expect(textNodes("")).toEqual([]);
	});

	it("reuses the extraction for the same innerHTML", () => {
		const html = "<p>cached <b>value</b></p>";
		expect(textNodes(html)).toBe(textNodes(html));
	});
});

describe("rewriteTextNodes", () => {
	it("rewrites only the targeted node and keeps the markup", () => {
		const html = "<p class=lead>Hello <b>Hello</b></p>";
		expect(rewriteTextNodes(html, new Map([[1, "Bye"]]))).toMatch(/^<p class="lead">Hello <b>Bye<\/b><\/p>$/);
	});

	it("escapes replacement text instead of inserting markup", () => {
		expect(rewriteTextNodes("plain", new Map([[0, "<img src=x onerror=alert(1)>"]]))).toBe(
			"&lt;img src=x onerror=alert(1)&gt;",
		);
	});

	it("counts nodes the same way textNodes does", () => {
		const html = "<style>p{}</style> <p>one</p><p>two</p>";
		const index = textNodes(html).indexOf("two");
		expect(rewriteTextNodes(html, new Map([[index, "2"]]))).toBe("<style>p{}</style> <p>one</p><p>2</p>");
	});
});

describe("reordersText", () => {
	it("flags template tags the parser moves out of a table", () => {
		expect(
			reordersText("<table>{% for row in rows %}<tr><td>{{ row.name }}</td></tr>{% endfor %}</table>"),
		).toBe(true);
		expect(reordersText("<table><tr>{{ cell }}<td>x</td></tr></table>")).toBe(true);
	});

	it("leaves ordinary HTML and template tags that parse in place alone", () => {
		expect(reordersText("<p class=sale>Sale<br/>&copy; {{ year }}</p>")).toBe(false);
		expect(reordersText("<ul>{% for i in items %}<li>{{ i }}</li>{% endfor %}</ul>")).toBe(false);
		expect(reordersText("<p>{% if x %}<div>y</div>{% endif %}</p>")).toBe(false);
		expect(reordersText("<table><tr><td>no templates</td></tr></table>")).toBe(false);
	});

	it("marks the text of such HTML read-only", () => {
		const innerHTML = "<table>{% for row in rows %}<tr><td>Name</td></tr>{% endfor %}</table>";
		const [field] = ofKind(fieldsOf({ blockId: "b", innerHTML }), "text");
		expect(field.readOnlyReason).toBeTruthy();
	});
});

describe("layer name and tag", () => {
	it("lists the layer name and tag", () => {
		const fields = fieldsOf({ blockId: "b", blockName: "Hero", element: "section" });
		expect(ofKind(fields, "name")).toEqual([
			{ blockId: "b", kind: "name", path: ["blockName"], value: "Hero", label: "Layer name" },
		]);
		expect(ofKind(fields, "tag")).toEqual([
			{ blockId: "b", kind: "tag", path: ["element"], value: "section", label: "Tag" },
		]);
	});

	it("marks the root's tag read-only", () => {
		const [tag] = ofKind(fieldsOf({ blockId: "root", element: "div", originalElement: "body" }), "tag");
		expect(tag.readOnlyReason).toBeTruthy();
	});
});

describe("style fields", () => {
	const fields = ofKind(
		fieldsOf({
			blockId: "b",
			baseStyles: { color: "red", fontWeight: 600, __last_display: "flex", display: "" },
			tabletStyles: { "hover:backgroundColor": "var(--brand)" },
			mobileStyles: { "padding-top": "4px", opacity: null as unknown as string },
		}),
		"style",
	);

	it("searches each breakpoint separately and skips editor state and empty values", () => {
		expect(fields.map((field) => field.path)).toEqual([
			["baseStyles", "color"],
			["baseStyles", "fontWeight"],
			["tabletStyles", "hover:backgroundColor"],
			["mobileStyles", "padding-top"],
		]);
	});

	it("labels the kebab-case property with its breakpoint and state", () => {
		expect(fields.map((field) => field.label)).toEqual([
			"color",
			"font-weight",
			"background-color · Tablet · hover",
			"padding-top · Mobile",
		]);
		expect(fields[2]).toMatchObject({ property: "background-color", breakpoint: "tablet", state: "hover" });
	});

	it("flags numeric values", () => {
		expect(fields[1]).toMatchObject({ value: "600", numeric: true });
		expect(fields[0].numeric).toBeUndefined();
	});
});

describe("attribute and class fields", () => {
	const fields = fieldsOf({
		blockId: "b",
		attributes: { href: "/about", target: "" },
		customAttributes: { "data-id": 7 },
		classes: ["btn", "", "primary"],
	});

	it("lists attributes and custom attributes", () => {
		expect(ofKind(fields, "attribute")).toEqual([
			{
				blockId: "b",
				kind: "attribute",
				path: ["attributes", "href"],
				value: "/about",
				label: "href",
				property: "href",
			},
			{
				blockId: "b",
				kind: "attribute",
				path: ["customAttributes", "data-id"],
				value: "7",
				label: "data-id",
				property: "data-id",
				numeric: true,
			},
		]);
	});

	it("lists each class with its position", () => {
		expect(ofKind(fields, "class").map(({ value, index }) => [value, index])).toEqual([
			["btn", 0],
			["primary", 2],
		]);
	});
});

describe("data fields", () => {
	it("lists the data key and each dynamic value", () => {
		const fields = fieldsOf({
			blockId: "b",
			dataKey: { key: "item.title", property: "innerHTML", type: "key" },
			dynamicValues: [
				{ key: "item.image", property: "src", type: "attribute" },
				{ key: "", property: "alt", type: "attribute" },
				{ key: "item.url", property: "href", type: "attribute" },
			],
		});
		expect(ofKind(fields, "data").map(({ path, value, label }) => [path, value, label])).toEqual([
			[["dataKey", "key"], "item.title", "Data · innerHTML"],
			[["dynamicValues", 0, "key"], "item.image", "Data · src"],
			[["dynamicValues", 2, "key"], "item.url", "Data · href"],
		]);
	});
});

it("marks every field read-only when the block is", () => {
	const fields = fieldsOf({ blockId: "b", blockName: "Card", element: "div" }, "Open the component");
	expect(fields.every((field) => field.readOnlyReason === "Open the component")).toBe(true);
});
