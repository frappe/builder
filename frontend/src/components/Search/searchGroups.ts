import type { FieldMatch, SearchOccurrence, SearchResults } from "@/utils/search";
import type { SearchSource } from "./searchSource";

export interface SearchedSource {
	source: SearchSource;
	results: SearchResults;
}

export interface MatchRow extends SearchedSource {
	key: string;
	blockId: string;
	blockKey: string;
	match: FieldMatch;
	occurrence: SearchOccurrence;
}

// one block's matches; its rows are built only once the block is shown or stepped through
export class BlockGroup {
	readonly key: string;
	private builtRows?: MatchRow[];

	constructor(
		readonly searched: SearchedSource,
		readonly blockId: string,
		readonly matches: FieldMatch[],
		readonly count: number,
	) {
		this.key = `${searched.source.document.id}|${blockId}`;
	}

	get source() {
		return this.searched.source;
	}

	get rows() {
		this.builtRows ??= this.matches.flatMap((match) =>
			match.occurrences.map((occurrence) => ({
				...this.searched,
				key: occurrence.key,
				blockId: this.blockId,
				blockKey: this.key,
				match,
				occurrence,
			})),
		);
		return this.builtRows;
	}
}

export interface SourceGroup extends SearchedSource {
	count: number;
	blocks: BlockGroup[];
}

export interface VisibleBlock {
	block: BlockGroup;
	rows: MatchRow[];
}

export interface VisibleSource extends SearchedSource {
	count: number;
	blocks: VisibleBlock[];
}

export interface ResultWindow {
	start: number;
	end: number;
}

export function groupResults(searched: SearchedSource[]): SourceGroup[] {
	return searched
		.filter(({ results }) => results.count)
		.map((entry) => ({
			...entry,
			count: entry.results.count,
			blocks: entry.results.blocks.map(
				({ blockId, matches, count }) => new BlockGroup(entry, blockId, matches, count),
			),
		}));
}

// a collapsed block takes one place in the list, its header
const sizeOf = (block: BlockGroup, isCollapsed: (key: string) => boolean) =>
	isCollapsed(block.key) ? 1 : block.count;

/**
 * The rows in the window, where a collapsed block counts as one; the rest wait behind
 * "Show earlier" and "Show more". A window past the end slides back to show the last rows.
 */
export function limitGroups(
	groups: SourceGroup[],
	window: ResultWindow,
	isCollapsed: (key: string) => boolean,
) {
	const total = groups.reduce(
		(sum, group) => sum + group.blocks.reduce((size, block) => size + sizeOf(block, isCollapsed), 0),
		0,
	);
	const length = window.end - window.start;
	const start = Math.max(0, Math.min(window.start, total - length));
	const end = start + length;
	let position = 0;
	const visible: VisibleSource[] = [];
	for (const group of groups) {
		const blocks: VisibleBlock[] = [];
		for (const block of group.blocks) {
			const size = sizeOf(block, isCollapsed);
			const from = Math.min(size, Math.max(0, start - position));
			const to = Math.min(size, Math.max(0, end - position));
			position += size;
			if (to <= from) continue;
			blocks.push({ block, rows: isCollapsed(block.key) ? [] : block.rows.slice(from, to) });
		}
		if (blocks.length)
			visible.push({ source: group.source, results: group.results, count: group.count, blocks });
	}
	return { visible, hiddenBefore: start, hiddenAfter: Math.max(0, total - end) };
}

// where a row sits in the list limitGroups windows over
export function positionOf(groups: SourceGroup[], row: MatchRow, isCollapsed: (key: string) => boolean) {
	let position = 0;
	for (const group of groups) {
		for (const block of group.blocks) {
			if (block.key === row.blockKey) {
				return position + (isCollapsed(block.key) ? 0 : block.rows.findIndex(({ key }) => key === row.key));
			}
			position += sizeOf(block, isCollapsed);
		}
	}
	return -1;
}
