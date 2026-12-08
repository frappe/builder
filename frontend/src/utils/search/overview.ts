import { __ } from "@/translation";
import { matchesFilter, type FieldFilter, type SearchDocument } from "./document";
import type { SearchField } from "./fields";
import {
	cssTokens,
	cssUrls,
	SearchQuery,
	type FieldKind,
	type QueryInput,
	type SearchOptions,
} from "./query";

export type OverviewSectionId =
	| "tokens"
	| "colors"
	| "fonts"
	| "fontSizes"
	| "spacing"
	| "radius"
	| "links"
	| "images"
	| "classes"
	| "tags"
	| "dataKeys";

export interface OverviewToken {
	name: string;
	token_name?: string;
}

export interface OverviewItem {
	value: string;
	display: string;
	count: number;
	kind: FieldKind;
	// set when every use is on the same style property or attribute
	property?: string;
	// what clicking the item searches for, with the options and filter that find exactly the uses counted
	query: QueryInput;
	options: Partial<SearchOptions>;
	filter: FieldFilter;
	swatch?: string;
	// a var(--id) whose Builder Token no longer exists
	missing?: boolean;
}

export interface OverviewSection {
	id: OverviewSectionId;
	label: string;
	items: OverviewItem[];
}

type Entry = Omit<OverviewItem, "filter" | "options" | "count"> & {
	section: OverviewSectionId;
	kinds: Set<FieldKind>;
	properties: Set<string>;
};

const SECTION_LABELS: Record<OverviewSectionId, () => string> = {
	tokens: () => __("Tokens"),
	colors: () => __("Colors"),
	fonts: () => __("Fonts"),
	fontSizes: () => __("Font sizes"),
	spacing: () => __("Spacing"),
	radius: () => __("Radius"),
	links: () => __("Links"),
	images: () => __("Images"),
	classes: () => __("Classes"),
	tags: () => __("Tags"),
	dataKeys: () => __("Data keys"),
};

// how each section's items are searched: a whole value (a whole URL, class or data key), a whole
// url() argument, or a whole CSS token inside a style value
const SECTION_OPTIONS: Record<OverviewSectionId, Partial<SearchOptions>> = {
	tokens: {},
	colors: {},
	fonts: { wholeValue: ["style"] },
	fontSizes: { wholeValue: ["style"] },
	spacing: {},
	radius: {},
	links: { wholeValue: ["attribute"], matchCase: true },
	images: { wholeValue: ["attribute"], wholeUrl: true, matchCase: true },
	classes: { matchCase: true },
	tags: {},
	dataKeys: { wholeValue: ["data"], matchCase: true },
};
// CSS values and tags are case-insensitive, and so is the search these sections run
const CASE_INSENSITIVE = new Set<OverviewSectionId>([
	"colors",
	"fonts",
	"fontSizes",
	"spacing",
	"radius",
	"tags",
]);

const TOKEN_REFERENCE = /var\(\s*--([\w-]+)/g;
const COLOR_LITERAL = /#(?:[\da-f]{8}|[\da-f]{6}|[\da-f]{3,4})(?![\w-])|\b(?:rgb|hsl)a?\([^()]*\)/gi;
const NOT_NAMED_COLORS = new Set([
	"inherit",
	"initial",
	"unset",
	"revert",
	"currentcolor",
	"transparent",
	"none",
	"auto",
]);
const MEDIA_TAGS = new Set(["img", "video", "source"]);

const isColorProperty = (property = "") =>
	property.endsWith("color") || ["fill", "stroke"].includes(property);
const isSpacingProperty = (property = "") => /^(padding|margin)(-|$)|^(row-|column-)?gap$/.test(property);
const isRadiusProperty = (property = "") => /^border-(.+-)?radius$/.test(property);
// shorthand parts, keeping calc(10px + 5%) whole; the "/" of 8px / 4px and !important aren't values
const cssParts = (value: string) =>
	(value.match(/(?:[^\s(]+|\([^)]*\))+/g) || []).filter((part) => part !== "/" && part !== "!important");

// the distinct values of one field kind and property, how often each occurs, and which hold each CSS token
class ValueGroup {
	readonly uses = new Map<string, number>();
	private byToken?: Map<string, string[]>;

	constructor(readonly field: SearchField) {}

	add(value: string) {
		this.uses.set(value, (this.uses.get(value) ?? 0) + 1);
	}

	// the values a query can match in: those holding the rarest of its required tokens, or all of them
	candidates(query: SearchQuery): Iterable<string> {
		const tokens = query.requiredTokens(this.field.kind);
		if (!tokens.length) return this.uses.keys();
		const index = this.tokenIndex();
		const holding = tokens.map((token) => index.get(token) ?? []);
		return holding.reduce((rarest, values) => (values.length < rarest.length ? values : rarest));
	}

	private tokenIndex() {
		if (this.byToken) return this.byToken;
		this.byToken = new Map();
		for (const value of this.uses.keys()) {
			for (const token of new Set(cssTokens(value))) {
				if (!this.byToken.has(token)) this.byToken.set(token, []);
				this.byToken.get(token)!.push(value);
			}
		}
		return this.byToken;
	}
}

// fields grouped by kind and property, so each distinct value is read, and searched for an item, once
class FieldValues {
	private groups = new Map<FieldKind, Map<string, ValueGroup>>();

	constructor(fields: SearchField[]) {
		for (const field of fields) {
			if (!this.groups.has(field.kind)) this.groups.set(field.kind, new Map());
			const byProperty = this.groups.get(field.kind)!;
			const property = field.property ?? "";
			if (!byProperty.has(property)) byProperty.set(property, new ValueGroup(field));
			byProperty.get(property)!.add(field.value);
		}
	}

	// matchesFilter reads only a field's kind and property, so one field stands for its group
	matching(filter: FieldFilter) {
		return this.groupsFor(filter).filter((group) => matchesFilter(group.field, filter));
	}

	// the matches SearchDocument.search finds in these fields for the query and filter
	count(query: SearchQuery, filter: FieldFilter) {
		let count = 0;
		for (const group of this.matching(filter)) {
			for (const value of group.candidates(query)) {
				count += query.findAll(value, group.field.kind).length * group.uses.get(value)!;
			}
		}
		return count;
	}

	// the groups of the filter's kinds and properties, found by key
	private groupsFor({ kinds, properties }: FieldFilter) {
		const byKind = kinds?.length ? kinds.map((kind) => this.groups.get(kind)) : [...this.groups.values()];
		return byKind.flatMap((byProperty) => {
			if (!byProperty) return [];
			if (!properties?.length) return [...byProperty.values()];
			return properties.flatMap((property) => byProperty.get(property) ?? []);
		});
	}
}

const isMediaTag = ({ kind, value }: SearchField) => kind === "tag" && MEDIA_TAGS.has(value.toLowerCase());
const isSource = ({ kind, property }: SearchField) => kind === "attribute" && property === "src";

// the src values used on an image, video or source block. A duplicated page keeps its block ids, so
// each block's tag is looked up in its own document.
function mediaSources(documents: SearchDocument[]) {
	const sources = new Set<string>();
	for (const document of documents) {
		const fields = document.fields();
		const media = new Set(fields.filter(isMediaTag).map(({ blockId }) => blockId));
		for (const field of fields) if (isSource(field) && media.has(field.blockId)) sources.add(field.value);
	}
	return sources;
}

class Overview {
	private sections = new Map<OverviewSectionId, Map<string, Entry>>();
	private tokens: Map<string, OverviewToken>;

	constructor(
		private values: FieldValues,
		// src values are images only on media blocks, whatever the filter
		private mediaSources: Set<string>,
		tokens: OverviewToken[],
	) {
		this.tokens = new Map(tokens.map((token) => [token.name, token]));
	}

	collect(filter: FieldFilter) {
		for (const group of this.values.matching(filter)) {
			for (const value of group.uses.keys()) this.collectValue(group.field, value);
		}
		return this;
	}

	// each item counted by the search clicking it runs, so the two always agree
	result(): OverviewSection[] {
		const ids = Object.keys(SECTION_LABELS) as OverviewSectionId[];
		return ids
			.map((id) => ({
				id,
				label: SECTION_LABELS[id](),
				items: [...(this.sections.get(id)?.values() ?? [])]
					.map((entry) => toItem(entry, this.values))
					.filter((item) => item.count)
					.sort(byCount),
			}))
			.filter((section) => section.items.length);
	}

	private collectValue(field: SearchField, value: string) {
		if (field.kind === "style") this.collectStyle(field, value);
		if (field.kind === "attribute") this.collectAttribute(field, value);
		if (field.kind === "class") this.add("classes", field, value);
		if (field.kind === "tag") this.add("tags", field, value.toLowerCase());
		if (field.kind === "data") this.add("dataKeys", field, value);
	}

	private collectStyle(field: SearchField, value: string) {
		const { property } = field;
		const hasToken = value.includes("var(");
		if (hasToken) for (const [, name] of value.matchAll(TOKEN_REFERENCE)) this.addToken(field, name);
		for (const [color] of value.matchAll(COLOR_LITERAL)) this.add("colors", field, color, { swatch: color });
		const isNamedColor = /^[a-z]+$/i.test(value) && !NOT_NAMED_COLORS.has(value.toLowerCase());
		if (isColorProperty(property) && isNamedColor) this.add("colors", field, value, { swatch: value });
		for (const { start, end } of cssUrls(value)) this.add("images", field, value.slice(start, end));
		// token references are listed under Tokens
		if (hasToken) return;
		if (property === "font-family") this.add("fonts", field, value);
		if (property === "font-size") this.add("fontSizes", field, value);
		if (isSpacingProperty(property)) cssParts(value).forEach((part) => this.add("spacing", field, part));
		if (isRadiusProperty(property)) cssParts(value).forEach((part) => this.add("radius", field, part));
	}

	private collectAttribute(field: SearchField, value: string) {
		if (field.property === "href") this.add("links", field, value);
		if (field.property === "src" && this.mediaSources.has(value)) this.add("images", field, value);
	}

	private addToken(field: SearchField, name: string) {
		const token = this.tokens.get(name);
		const display = token ? token.token_name || name : __("Missing token");
		this.add("tokens", field, name, { display, missing: !token, query: { token: name } });
	}

	// field stands for its kind and property; the value is what is listed
	private add(section: OverviewSectionId, field: SearchField, value: string, extra: Partial<Entry> = {}) {
		if (!this.sections.has(section)) this.sections.set(section, new Map());
		const entries = this.sections.get(section)!;
		const key = CASE_INSENSITIVE.has(section) ? value.toLowerCase() : value;
		if (!entries.has(key)) entries.set(key, this.entry(section, field, value, extra));
		const entry = entries.get(key)!;
		entry.kinds.add(field.kind);
		// a data field's property is where its value goes, not something to filter on
		if (field.property && field.kind !== "data") entry.properties.add(field.property);
	}

	private entry(section: OverviewSectionId, field: SearchField, value: string, extra: Partial<Entry>): Entry {
		const base = { section, value, display: value, kind: field.kind, query: value };
		return { ...base, kinds: new Set(), properties: new Set(), ...extra };
	}
}

function toItem({ section, kinds, properties, ...entry }: Entry, values: FieldValues): OverviewItem {
	const filter: FieldFilter = { kinds: [...kinds] };
	if (properties.size) filter.properties = [...properties];
	const options = SECTION_OPTIONS[section];
	const count = values.count(new SearchQuery(entry.query, options), filter);
	const item = { ...entry, count, options, filter };
	return properties.size === 1 ? { ...item, property: [...properties][0] } : item;
}

const collator = new Intl.Collator();
const byCount = (a: OverviewItem, b: OverviewItem) =>
	b.count - a.count || collator.compare(a.display, b.display);

// an inventory of what the documents use. The filter narrows what is listed; each item counts what
// its own search finds in all the documents.
export function buildOverview(
	documents: SearchDocument[],
	tokens: OverviewToken[] = [],
	filter: FieldFilter = {},
): OverviewSection[] {
	const values = new FieldValues(documents.flatMap((document) => document.fields()));
	return new Overview(values, mediaSources(documents), tokens).collect(filter).result();
}
