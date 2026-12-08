import type Block from "@/block";
import { __ } from "@/translation";
import { toRaw, unref } from "vue";
import type { FieldKind } from "./query";
import { reordersText, textNodes } from "./textNodes";

export type FieldPath = (string | number)[];
export type Breakpoint = "desktop" | "tablet" | "mobile";

export interface SearchField {
	blockId: string;
	kind: FieldKind;
	// where the value lives on the block's own data; an inherited value is overridden there
	path: FieldPath;
	value: string;
	label: string;
	property?: string;
	breakpoint?: Breakpoint;
	state?: string;
	// text: visible text node index; class: position in the block's classes (component's first);
	// data on the whole ["dynamicValues"] path: position in the effective dynamic values
	index?: number;
	inherited?: boolean;
	// the stored value is a number (fontWeight: 600) and stays one when the replacement is numeric
	numeric?: boolean;
	readOnlyReason?: string;
}

// one block's stored data, from a live canvas Block or a page's plain JSON
export interface BlockSource {
	readonly blockId: string;
	own(key: string): unknown;
	// the component definition block an instance inherits from
	component(): BlockSource | null;
	children(): BlockSource[];
	describe(): string;
}

export class JsonBlockSource implements BlockSource {
	constructor(private data: BlockOptions) {}

	get blockId() {
		return this.data.blockId || "";
	}

	own(key: string) {
		return this.data[key];
	}

	component() {
		return null;
	}

	children() {
		const children = Array.isArray(this.data.children) ? this.data.children : [];
		return children.filter(Boolean).map((child) => new JsonBlockSource(child as BlockOptions));
	}

	describe() {
		return this.data.blockName || this.data.element || "";
	}
}

// reads raw data, so indexing a large canvas doesn't register a reactive dependency per value
export class LiveBlockSource implements BlockSource {
	private raw: Block;

	constructor(private block: Block) {
		this.raw = toRaw(block);
	}

	get blockId() {
		return this.raw.blockId;
	}

	own(key: string) {
		return toRaw((this.raw as BlockOptions)[key]);
	}

	component() {
		// a computed stored on the instance; only the reactive proxy unwraps it
		const reference = unref(this.raw.referenceComponent as unknown) as Block | null;
		return reference ? new LiveBlockSource(reference) : null;
	}

	children() {
		return (this.raw.children || []).map((child) => new LiveBlockSource(child));
	}

	describe() {
		return this.block.getBlockDescription();
	}
}

type MapEntry = { key: string; value: unknown; inherited: boolean };
type DataKeyValue = { key: string; property?: string; inherited: boolean };

const STYLE_MAPS = [
	{ map: "baseStyles", breakpoint: "desktop" },
	{ map: "tabletStyles", breakpoint: "tablet" },
	{ map: "mobileStyles", breakpoint: "mobile" },
] as const;
const ATTRIBUTE_MAPS = ["attributes", "customAttributes"];

const isSearchable = (value: unknown) =>
	(typeof value === "string" && value !== "") || typeof value === "number";

const toKebabCase = (property: string) => property.replace(/([a-z0-9])([A-Z])/g, "$1-$2").toLowerCase();

const breakpointLabel = (breakpoint: Breakpoint) =>
	breakpoint === "tablet" ? __("Tablet") : breakpoint === "mobile" ? __("Mobile") : "";

const joinLabel = (...parts: (string | undefined)[]) => parts.filter(Boolean).join(" · ");

type StyleKey = Pick<SearchField, "property" | "state" | "label">;
// style keys repeat across blocks, so parsing them once keeps indexing a large page fast
const styleKeys = new Map<string, StyleKey>();

function parseStyleKey(key: string, breakpoint: Breakpoint): StyleKey {
	const separator = key.indexOf(":");
	const state = separator === -1 ? undefined : key.slice(0, separator);
	const property = toKebabCase(key.slice(separator + 1));
	return { property, state, label: joinLabel(property, breakpointLabel(breakpoint), state) };
}

function styleKey(key: string, breakpoint: Breakpoint) {
	const cacheKey = `${breakpoint}|${key}`;
	if (!styleKeys.has(cacheKey)) styleKeys.set(cacheKey, parseStyleKey(key, breakpoint));
	return styleKeys.get(cacheKey)!;
}

export function getIn(value: unknown, path: FieldPath) {
	return path.reduce((object: any, key) => (object == null ? undefined : toRaw(object)[key]), value);
}

export const clone = <T>(value: T): T =>
	value && typeof value === "object" ? JSON.parse(JSON.stringify(value)) : value;

// effective values of one block (own data over its component's) and the fields searched in them
export class BlockFields {
	private componentFields?: BlockFields | null;
	// the values as they were when the fields were read: a replace is checked against what was
	// searched, so an edit made on the canvas since shows up as a conflict instead of being overwritten
	private searched = new Map<string, unknown>();

	constructor(
		readonly source: BlockSource,
		private readOnlyReason?: string,
	) {}

	get blockId() {
		return this.source.blockId;
	}

	get component() {
		if (this.componentFields === undefined) {
			const component = this.source.component();
			this.componentFields = component && new BlockFields(component);
		}
		return this.componentFields;
	}

	// the own value at path when the fields were read, as a replace's op compares it
	ownValue(path: FieldPath) {
		return this.remember(`own|${path.join(".")}`, () =>
			clone(toRaw(getIn(this.source.own(String(path[0])), path.slice(1)))),
		);
	}

	isRoot() {
		return this.source.own("originalElement") === "body";
	}

	innerHTML() {
		return this.remember("innerHTML", () => this.inheritable("innerHTML"));
	}

	element() {
		return this.inheritable("element");
	}

	mapEntries(map: string): MapEntry[] {
		const own = (this.source.own(map) || {}) as Record<string, unknown>;
		const entries: MapEntry[] = [];
		for (const entry of this.component?.mapEntries(map) || []) {
			if (!(entry.key in own)) entries.push({ ...entry, inherited: true });
		}
		for (const key in own) entries.push({ key, value: own[key], inherited: false });
		return entries;
	}

	classes(): { inherited: string[]; own: string[] } {
		return this.remember("classes", () => {
			const own = this.list<string>("classes").filter((value) => typeof value === "string");
			const component = this.component?.classes();
			return { inherited: component ? [...component.inherited, ...component.own] : [], own };
		});
	}

	dataKey(): DataKeyValue | null {
		const own = this.source.own("dataKey") as BlockDataKey | null;
		if (own?.key) return { key: own.key, property: own.property, inherited: false };
		const inherited = this.component?.dataKey();
		return inherited ? { ...inherited, inherited: true } : null;
	}

	dynamicValues(): { own: BlockDataKey[]; inherited: BlockDataKey[] } {
		return this.remember("dynamicValues", () => {
			const own = clone(this.list<BlockDataKey>("dynamicValues"));
			const properties = new Set(own.map((value) => value?.property));
			const component = this.component?.dynamicValues();
			const componentValues = component ? [...component.own, ...component.inherited] : [];
			return { own, inherited: componentValues.filter((value) => value && !properties.has(value.property)) };
		});
	}

	fields(): SearchField[] {
		const fields = [
			...this.nameFields(),
			...this.tagFields(),
			...this.textFields(),
			...this.styleFields(),
			...this.attributeFields(),
			...this.classFields(),
			...this.dataFields(),
		];
		for (const { path } of fields) this.ownValue(path);
		return fields;
	}

	private remember<T>(key: string, read: () => T): T {
		if (!this.searched.has(key)) this.searched.set(key, read());
		return this.searched.get(key) as T;
	}

	// other pages' JSON is only as tidy as whatever saved it
	private list<T>(key: string): T[] {
		const value = this.source.own(key);
		return Array.isArray(value) ? value : [];
	}

	private inheritable(key: string): { value: string; inherited: boolean } {
		const own = this.source.own(key);
		if (own) return { value: String(own), inherited: false };
		const value = this.component?.inheritable(key).value || "";
		return { value, inherited: Boolean(value) };
	}

	private field(
		kind: FieldKind,
		path: FieldPath,
		value: string,
		label: string,
		extra: Partial<SearchField> = {},
	): SearchField {
		const field: SearchField = { blockId: this.blockId, kind, path, value, label };
		for (const key in extra) {
			const extraValue = extra[key as keyof SearchField];
			if (extraValue !== undefined && extraValue !== false) (field as any)[key] = extraValue;
		}
		if (this.readOnlyReason) field.readOnlyReason = this.readOnlyReason;
		return field;
	}

	private nameFields() {
		const name = this.source.own("blockName");
		return typeof name === "string" && name
			? [this.field("name", ["blockName"], name, __("Layer name"))]
			: [];
	}

	private tagFields() {
		const { value, inherited } = this.element();
		if (!value) return [];
		// the root's tag is fixed, the Tag control hides it too
		const readOnlyReason = this.isRoot() ? __("The root block's tag can't be changed") : undefined;
		return [this.field("tag", ["element"], value, __("Tag"), { inherited, readOnlyReason })];
	}

	private textFields() {
		const { value, inherited } = this.innerHTML();
		const readOnlyReason = reordersText(value)
			? __("This HTML has template tags inside a table; edit it in the HTML editor")
			: undefined;
		return textNodes(value).flatMap((text, index) =>
			text.trim() ? [this.field("text", ["innerHTML"], text, "", { index, inherited, readOnlyReason })] : [],
		);
	}

	private styleFields() {
		return STYLE_MAPS.flatMap(({ map, breakpoint }) =>
			this.mapEntries(map)
				// __last_display and friends are editor state, not styles
				.filter(({ key, value }) => !key.startsWith("__") && isSearchable(value))
				.map(({ key, value, inherited }) => {
					const { property, state, label } = styleKey(key, breakpoint);
					const numeric = typeof value === "number";
					return this.field("style", [map, key], String(value), label!, {
						property,
						breakpoint,
						state,
						inherited,
						numeric,
					});
				}),
		);
	}

	private attributeFields() {
		return ATTRIBUTE_MAPS.flatMap((map) =>
			this.mapEntries(map)
				.filter(({ value }) => isSearchable(value))
				.map(({ key, value, inherited }) =>
					this.field("attribute", [map, key], String(value), key, {
						property: key,
						inherited,
						numeric: typeof value === "number",
					}),
				),
		);
	}

	private classFields() {
		const { inherited, own } = this.classes();
		const readOnlyReason = __("This class comes from the component and can't be removed here");
		return [
			...inherited.map((value, index) =>
				this.field("class", ["classes"], value, __("Class"), { index, inherited: true, readOnlyReason }),
			),
			...own.map((value, index) =>
				this.field("class", ["classes"], value, __("Class"), { index: inherited.length + index }),
			),
		].filter((field) => field.value);
	}

	private dataFields() {
		const dataKey = this.dataKey();
		const dataKeyFields = dataKey
			? [this.dataField(["dataKey", "key"], dataKey.key, dataKey.property, { inherited: dataKey.inherited })]
			: [];
		return [...dataKeyFields, ...this.dynamicValueFields()];
	}

	private dynamicValueFields() {
		const { own, inherited } = this.dynamicValues();
		// overriding an inherited value adds an entry to the list, so every edit here rewrites the whole list
		const wholeList = inherited.some((value) => value.key);
		return [...own, ...inherited].flatMap((value, index) => {
			if (!value?.key) return [];
			const path = wholeList ? ["dynamicValues"] : ["dynamicValues", index, "key"];
			return [
				this.dataField(path, value.key, value.property, {
					index: wholeList ? index : undefined,
					inherited: index >= own.length,
				}),
			];
		});
	}

	private dataField(path: FieldPath, key: string, property?: string, extra: Partial<SearchField> = {}) {
		return this.field("data", path, key, joinLabel(__("Data"), property), { property, ...extra });
	}
}
