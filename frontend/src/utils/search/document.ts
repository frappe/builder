import type Block from "@/block";
import { BlockFields, JsonBlockSource, LiveBlockSource, type BlockSource, type SearchField } from "./fields";
import type { FieldKind, ReplacementInput, SearchQuery, TextRange } from "./query";

export interface FieldFilter {
	kinds?: FieldKind[];
	// substring of the kebab-case style property or attribute name ("padding" finds padding-top)
	property?: string;
	// exact property names, as set by an overview item
	properties?: string[];
}

export interface DocumentOptions {
	// keeps occurrence keys apart across documents: the page name, or the component name
	id?: string;
	title?: string;
	// search only these blocks and their descendants
	scope?: string[];
	// set on every field, e.g. for component definitions that are searched but not replaced
	readOnlyReason?: string;
}

export interface SearchOccurrence extends TextRange {
	key: string;
}

// where a field's value sits on its block: the parts of an occurrence key besides its offset
export type FieldLocation = Pick<SearchField, "blockId" | "path" | "index">;

export interface FieldMatch {
	field: SearchField;
	occurrences: SearchOccurrence[];
}

export interface BlockMatches {
	blockId: string;
	matches: FieldMatch[];
	count: number;
}

function collectBlocks(root: BlockSource, scope: string[] = []) {
	const inScope = new Set(scope);
	const blocks: BlockSource[] = [];
	const visit = (block: BlockSource, ancestorInScope: boolean) => {
		const included = ancestorInScope || !inScope.size || inScope.has(block.blockId);
		if (included) blocks.push(block);
		block.children().forEach((child) => visit(child, included));
	};
	visit(root, false);
	return blocks;
}

export function matchesFilter(field: SearchField, { kinds, property, properties }: FieldFilter) {
	if (kinds?.length && !kinds.includes(field.kind)) return false;
	if (properties?.length && !properties.includes(field.property ?? "")) return false;
	const term = property?.trim().toLowerCase();
	return !term || Boolean(field.property?.toLowerCase().includes(term));
}

// a block tree to search: the live canvas, or another page's or component's JSON
export class SearchDocument {
	readonly id: string;
	readonly title: string;
	readonly readOnlyReason?: string;
	private readonly blocks: Map<string, BlockFields>;
	private indexedFields: SearchField[] | null = null;
	private keyPrefixes = new WeakMap<SearchField, string>();
	private fieldsByPrefix: Map<string, SearchField> | null = null;

	static fromBlock(root: Block, options: DocumentOptions = {}) {
		return new SearchDocument(new LiveBlockSource(root), options);
	}

	static fromJSON(root: BlockOptions, options: DocumentOptions = {}) {
		return new SearchDocument(new JsonBlockSource(root), options);
	}

	constructor(root: BlockSource, options: DocumentOptions = {}) {
		this.id = options.id ?? "";
		this.title = options.title ?? "";
		this.readOnlyReason = options.readOnlyReason;
		const blocks = collectBlocks(root, options.scope);
		this.blocks = new Map(
			blocks.map((block) => [block.blockId, new BlockFields(block, this.readOnlyReason)]),
		);
	}

	get blockIds() {
		return [...this.blocks.keys()];
	}

	block(blockId: string) {
		return this.blocks.get(blockId);
	}

	describeBlock(blockId: string) {
		return this.blocks.get(blockId)?.source.describe() ?? "";
	}

	fields(filter: FieldFilter = {}) {
		this.indexedFields ??= [...this.blocks.values()].flatMap((block) => block.fields());
		const filtered = filter.kinds?.length || filter.property || filter.properties?.length;
		return filtered ? this.indexedFields.filter((field) => matchesFilter(field, filter)) : this.indexedFields;
	}

	search(query: SearchQuery, filter: FieldFilter = {}) {
		const matches: FieldMatch[] = [];
		if (query.isEmpty) return new SearchResults(this, query, matches);
		for (const field of this.fields(filter)) {
			const ranges = query.findAll(field.value, field.kind);
			if (!ranges.length) continue;
			const prefix = this.keyPrefix(field);
			matches.push({ field, occurrences: ranges.map((range) => ({ ...range, key: prefix + range.start })) });
		}
		return new SearchResults(this, query, matches);
	}

	// keyed by where it starts, so a replace elsewhere in the field can't pass its key on to another match
	occurrenceKey(location: FieldLocation, start: number) {
		return this.prefixOf(location) + start;
	}

	// the field an occurrence key was made in, if this document has it
	fieldOf(key: string) {
		this.fieldsByPrefix ??= new Map(this.fields().map((field) => [this.keyPrefix(field), field]));
		return this.fieldsByPrefix.get(key.slice(0, key.lastIndexOf("|") + 1));
	}

	private keyPrefix(field: SearchField) {
		let prefix = this.keyPrefixes.get(field);
		if (prefix === undefined) this.keyPrefixes.set(field, (prefix = this.prefixOf(field)));
		return prefix;
	}

	private prefixOf({ blockId, path, index }: FieldLocation) {
		return `${this.id}|${blockId}|${path.join(".")}|${index ?? ""}|`;
	}
}

export class SearchResults {
	private grouped: BlockMatches[] | null = null;

	constructor(
		readonly document: SearchDocument,
		readonly query: SearchQuery,
		readonly matches: FieldMatch[],
	) {}

	get count() {
		return this.matches.reduce((total, match) => total + match.occurrences.length, 0);
	}

	// matches grouped per block, in tree order
	get blocks() {
		this.grouped ??= this.groupByBlock();
		return this.grouped;
	}

	keys(blockId?: string) {
		return this.matches
			.filter((match) => !blockId || match.field.blockId === blockId)
			.flatMap((match) => match.occurrences.map((occurrence) => occurrence.key));
	}

	// whether Replace can change the match's field at all; per occurrence only exclusions differ
	canReplace({ field }: FieldMatch, replacement: ReplacementInput) {
		return !field.readOnlyReason && this.query.replaces(field.kind, replacement);
	}

	// what one occurrence becomes, or null when it can't be replaced
	replacementText(match: FieldMatch, occurrence: TextRange, replacement: ReplacementInput) {
		if (!this.canReplace(match, replacement)) return null;
		return this.query.replacementText(match.field.value, match.field.kind, occurrence, replacement);
	}

	private groupByBlock() {
		const groups = new Map<string, BlockMatches>();
		for (const match of this.matches) {
			const { blockId } = match.field;
			if (!groups.has(blockId)) groups.set(blockId, { blockId, matches: [], count: 0 });
			const group = groups.get(blockId)!;
			group.matches.push(match);
			group.count += match.occurrences.length;
		}
		return [...groups.values()];
	}
}
