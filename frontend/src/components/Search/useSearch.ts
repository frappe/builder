import type Block from "@/block";
import { runCommand } from "@/components/Commands";
import builderTokens from "@/data/builderToken";
import useBuilderStore from "@/stores/builderStore";
import useCanvasStore from "@/stores/canvasStore";
import { isCtrlOrCmd } from "@/utils/helpers";
import {
	buildOverview,
	defaultSearchOptions,
	Exclusions,
	SearchQuery,
	type FieldFilter,
	type FieldKind,
	type OverviewItem,
	type OverviewSectionId,
	type ReplacementInput,
	type SearchOptions,
} from "@/utils/search";
import { useStorage, watchDebounced } from "@vueuse/core";
import {
	computed,
	inject,
	nextTick,
	provide,
	reactive,
	ref,
	shallowRef,
	watch,
	type InjectionKey,
} from "vue";
import { focusRequests, SEARCH_TAB } from "./searchPanel";
import {
	groupResults,
	limitGroups,
	positionOf,
	type BlockGroup,
	type MatchRow,
	type ResultWindow,
	type SearchedSource,
} from "./searchGroups";
import type { SearchSource } from "./searchSource";
import { useSearchNavigation } from "./useSearchNavigation";
import { useSearchReplace } from "./useSearchReplace";
import { useLiveSource, useRemoteSources } from "./useSearchSources";

export type SearchScope = "selection" | "page" | "all";

export const PAGE_SIZE = 150;
// other pages are matched once typing pauses: they can be hundreds of trees, while the canvas keeps up with each key
const REMOTE_DEBOUNCE = 250;

// the server can only pre-filter on a plain run of letters and digits: JSON escaping and HTML entities hide the rest
function containsTerm(query: SearchQuery) {
	if (query.options.regex && !query.isToken) return null;
	const text = typeof query.input === "string" ? query.input : query.input.token;
	const runs = text.match(/[A-Za-z0-9]{3,}/g) || [];
	return runs.sort((a, b) => b.length - a.length)[0] ?? null;
}

function createState() {
	return {
		find: reactive({ text: "", token: null as string | null }),
		replace: reactive({ text: "", token: null as string | null }),
		options: reactive<SearchOptions>({ ...defaultSearchOptions, wholeValue: [] }),
		filter: reactive({ kinds: [] as FieldKind[], property: "", properties: [] as string[] }),
		showReplace: useStorage("builderSearchShowReplace", false),
		// an overview colour was picked: nudge towards replacing it with a token
		suggestToken: ref(false),
		scope: ref<SearchScope>("page"),
		scopeBlockIds: ref<string[]>([]),
		// replaced whole on each change, so checking a row doesn't subscribe to its key
		excluded: shallowRef(new Exclusions()),
		collapsed: shallowRef<ReadonlySet<string>>(new Set()),
		currentKey: ref<string | null>(null),
		resultWindow: ref<ResultWindow>({ start: 0, end: PAGE_SIZE }),
		// the row or block header under the pointer; only it renders its actions
		hoveredKey: ref<string | null>(null),
		// a replace changed the canvas and nothing was typed since, so Mod+Z in the inputs undoes it
		replacedSinceEdit: ref(false),
		// bumped when a new search starts over, so an older replace's Undo leaves the exclusions alone
		searchGeneration: ref(0),
		// bumped when picking an overview item, which moves the caret to Replace
		replaceFocusRequests: ref(0),
	};
}

function useSearchState() {
	const builderStore = useBuilderStore();
	const canvasStore = useCanvasStore();
	const state = createState();
	const { find, replace, options, filter, scope, scopeBlockIds } = state;

	const isOpen = computed(() => builderStore.leftPanelActiveTab === SEARCH_TAB);
	const canReplace = computed(() => !builderStore.readOnlyMode);
	const query = computed(
		() => new SearchQuery(find.token ? { token: find.token } : find.text, { ...options }),
	);
	const remoteQuery = shallowRef(query.value);
	watchDebounced(query, (settled) => (remoteQuery.value = settled), { debounce: REMOTE_DEBOUNCE });
	const replacement = computed<ReplacementInput>(() =>
		replace.token ? { token: replace.token } : replace.text,
	);
	const fieldFilter = computed<FieldFilter>(() => ({
		kinds: [...filter.kinds],
		property: filter.property,
		properties: [...filter.properties],
	}));

	const live = useLiveSource({
		isOpen: () => isOpen.value,
		scopeBlockIds: () => (scope.value === "selection" ? scopeBlockIds.value : undefined),
	});
	const remote = useRemoteSources({
		enabled: () => isOpen.value && scope.value === "all",
		contains: () => containsTerm(remoteQuery.value),
	});

	const liveSources = computed(() => (live.source.value ? [live.source.value] : []));
	// the open page or component is searched on its canvas, never from its saved copy
	const remoteSources = computed(() => {
		if (scope.value !== "all") return [];
		const openKind = live.isFragment() ? "component" : "page";
		const openName = live.source.value?.name;
		return remote.sources.value.filter((source) => !(source.kind === openKind && source.name === openName));
	});
	const sources = computed(() => [...liveSources.value, ...remoteSources.value]);

	const searchIn = (targets: SearchSource[], searchQuery: SearchQuery) =>
		targets.map((source) => ({ source, results: source.document.search(searchQuery, fieldFilter.value) }));
	const remoteSearched = computed(() => searchIn(remoteSources.value, remoteQuery.value));
	const searched = computed<SearchedSource[]>(() => [
		...searchIn(liveSources.value, query.value),
		...remoteSearched.value,
	]);
	// other pages still show an older query's results, or are loading
	const searchingPages = computed(
		() => scope.value === "all" && (remoteQuery.value !== query.value || remote.loading.value),
	);

	const groups = computed(() => groupResults(searched.value));
	const matchCount = computed(() => groups.value.reduce((total, group) => total + group.count, 0));
	const blockCount = computed(() => groups.value.reduce((total, group) => total + group.blocks.length, 0));
	// every row in order, built only when stepping through them
	const rows = computed(() => groups.value.flatMap((group) => group.blocks.flatMap((block) => block.rows)));

	// what the sources use: rebuilt with them, not each time the query is cleared
	const inventory = computed(() =>
		buildOverview(
			sources.value.map((source) => source.document),
			builderTokens.data || [],
			fieldFilter.value,
		),
	);
	const overview = computed(() =>
		isOpen.value && query.value.isEmpty && !query.value.error ? inventory.value : [],
	);

	const hasSelection = computed(() => Boolean(canvasStore.activeCanvas?.selectedBlocks?.length));
	// kept closed, not forgotten, while the canvas is read-only
	const replaceOpen = computed(() => state.showReplace.value && canReplace.value);
	// an empty replacement removes what it matches
	const deletes = computed(() => replaceOpen.value && !replace.token && replace.text === "");

	return {
		...state,
		isOpen,
		canReplace,
		replaceOpen,
		deletes,
		query,
		replacement,
		fieldFilter,
		live,
		remote,
		sources,
		searched,
		searchingPages,
		groups,
		matchCount,
		blockCount,
		rows,
		overview,
		hasSelection,
	};
}

type SearchState = ReturnType<typeof useSearchState>;

function useMatchList(state: SearchState) {
	const { excluded, collapsed, currentKey, resultWindow, searched, groups, replacement } = state;

	const isExcluded = (key: string) => excluded.value.has(key);
	const isCollapsed = (key: string) => collapsed.value.has(key);

	const limited = computed(() => limitGroups(groups.value, resultWindow.value, isCollapsed));
	const excludedCount = computed(() => {
		if (!excluded.value.size) return 0;
		return searched.value.reduce((total, { results }) => total + results.keys().filter(isExcluded).length, 0);
	});
	// a field edited elsewhere, all of whose matches were excluded, still holds some
	const excludedForEdits = computed(() => excluded.value.edited && excludedCount.value > 0);
	const allCollapsed = computed(
		() =>
			groups.value.length > 0 &&
			groups.value.every((group) => group.blocks.every((block) => isCollapsed(block.key))),
	);

	// what the row turns into, or null when Replace leaves it alone
	const preview = (row: MatchRow) =>
		row.results.replacementText(row.match, row.occurrence, replacement.value);
	const isReplaceable = (row: MatchRow) =>
		!isExcluded(row.key) && row.results.canReplace(row.match, replacement.value);

	// whether a field can take the replacement decides it for all of its matches but the excluded
	const hasReplaceableMatch = ({ results }: SearchedSource) =>
		results.matches.some(
			(match) =>
				results.canReplace(match, replacement.value) && match.occurrences.some(({ key }) => !isExcluded(key)),
		);
	const replaceableSources = computed(() => searched.value.filter(hasReplaceableMatch));
	const hasReplaceable = computed(() => replaceableSources.value.length > 0);
	const replaceablePages = computed(
		() =>
			new Set(
				replaceableSources.value
					.filter(({ source }) => source.kind !== "component")
					.map(({ source }) => source.name),
			),
	);
	const touchesOtherPages = computed(() =>
		replaceableSources.value.some(({ source }) => source.kind === "page"),
	);

	function toggleExcluded(keys: string[]) {
		const documents = searched.value.map(({ results }) => results.document);
		excluded.value = excluded.value.toggle(keys, documents);
	}

	function toggleCollapsed(block: BlockGroup) {
		const next = new Set(collapsed.value);
		if (!next.delete(block.key)) next.add(block.key);
		collapsed.value = next;
	}

	function expand(blockKey: string) {
		if (!isCollapsed(blockKey)) return;
		const next = new Set(collapsed.value);
		next.delete(blockKey);
		collapsed.value = next;
	}

	function toggleAllCollapsed() {
		const keys = groups.value.flatMap((group) => group.blocks.map((block) => block.key));
		collapsed.value = new Set(allCollapsed.value ? [] : keys);
	}

	function showMore() {
		resultWindow.value = { ...resultWindow.value, end: resultWindow.value.end + PAGE_SIZE };
	}

	function showEarlier() {
		resultWindow.value = { ...resultWindow.value, start: Math.max(0, resultWindow.value.start - PAGE_SIZE) };
	}

	// the current row must be rendered for the list to scroll to it; the list shows the rows around it
	function makeVisible(row: MatchRow) {
		expand(row.blockKey);
		const position = positionOf(groups.value, row, isCollapsed);
		const { start, end } = resultWindow.value;
		if (position < start || position >= end) {
			const from = Math.max(0, position - PAGE_SIZE / 2);
			resultWindow.value = { start: from, end: from + PAGE_SIZE };
		}
		currentKey.value = row.key;
	}

	return {
		isExcluded,
		isCollapsed,
		limited,
		excludedCount,
		excludedForEdits,
		allCollapsed,
		preview,
		isReplaceable,
		hasReplaceable,
		replaceablePages,
		touchesOtherPages,
		toggleExcluded,
		includeAll: () => (excluded.value = new Exclusions()),
		toggleCollapsed,
		toggleAllCollapsed,
		showMore,
		showEarlier,
		makeVisible,
	};
}

type MatchList = ReturnType<typeof useMatchList>;

function useSearchActions(state: SearchState, list: MatchList) {
	const canvasStore = useCanvasStore();
	const navigation = useSearchNavigation();
	const { replace, replacing } = useSearchReplace(() => state.remote.refresh());
	const { rows, currentKey, searched, excluded, replacement, canReplace, searchingPages } = state;
	// after replacing the current match, the row now at its position is the next one
	let pendingIndex: number | null = null;

	const currentIndex = () => rows.value.findIndex((row) => row.key === currentKey.value);

	function open(row: MatchRow) {
		list.makeVisible(row);
		return navigation.reveal(row);
	}

	function openBlock(block: BlockGroup) {
		if (block.rows[0]) open(block.rows[0]);
	}

	// stepping reveals rows on this canvas; opening another page waits for a click
	function focusRow(row: MatchRow) {
		if (row.source.isLive) open(row);
		else list.makeVisible(row);
	}

	function step(delta: 1 | -1) {
		const count = rows.value.length;
		if (!count) return;
		const index = currentIndex();
		focusRow(rows.value[index === -1 ? (delta > 0 ? 0 : count - 1) : (index + delta + count) % count]);
	}

	// the canvas or other pages were indexed again: exclusions in a field edited since are kept on all of its matches
	function carryExclusions() {
		excluded.value = excluded.value.carry(searched.value.map(({ results }) => results));
	}

	async function run(targets: SearchedSource[], skipped: ReadonlySet<string>) {
		const report = await replace(targets, replacement.value, skipped);
		if (!report) {
			// another replace may still be running, and carries them when it's done
			if (!replacing.value) carryExclusions();
			return 0;
		}
		const before = excluded.value;
		const generation = state.searchGeneration.value;
		excluded.value = before.replaced(report.moves, report.appliedOps);
		carryExclusions();
		// Undo puts the matches back where they were, and the keys from before the replace with them
		report.onUndo(() => {
			if (generation === state.searchGeneration.value) excluded.value = before;
		});
		state.replacedSinceEdit.value = report.changedCanvas;
		return report.replaced;
	}

	// typing on the canvas is committed as its own step and searched again before a replace reads it;
	// clicking a button in the panel doesn't focus it in every browser, so focusin can't be relied on
	async function stopTextEditing() {
		if (!canvasStore.editableBlock || canvasStore.showEditorDialog) return;
		canvasStore.editableBlock = null;
		await nextTick();
	}

	async function replaceAll() {
		await stopTextEditing();
		// until the search settles, other pages show an older query's results
		if (!canReplace.value || searchingPages.value || !list.hasReplaceable.value) return 0;
		return run(searched.value, excluded.value.keys);
	}

	// replaces just these occurrences, leaving every other match where it is
	async function replaceOnly(keys: string[]) {
		await stopTextEditing();
		if (!canReplace.value || !keys.length) return 0;
		const only = new Set(keys);
		const targets = searched.value.filter(({ results }) => results.keys().some((key) => only.has(key)));
		const others = new Set(targets.flatMap(({ results }) => results.keys()).filter((key) => !only.has(key)));
		return run(targets, others);
	}

	function replaceBlock(keys: string[]) {
		return replaceOnly(keys.filter((key) => !list.isExcluded(key)));
	}

	// with no current match, Enter replaces the first one it can
	async function replaceCurrent() {
		const current = currentIndex();
		const index = current === -1 ? rows.value.findIndex(list.isReplaceable) : current;
		const row = rows.value[index];
		if (!row || !list.isReplaceable(row)) return step(1);
		pendingIndex = index;
		if (!(await replaceOnly([row.key]))) pendingIndex = null;
	}

	// right after a replace, Mod+Z in the inputs undoes it on the canvas rather than the typing
	function undoReplaceKey(event: KeyboardEvent) {
		const key = event.key.toLowerCase();
		if (!state.replacedSinceEdit.value || !isCtrlOrCmd(event) || (key !== "z" && key !== "y")) return false;
		event.preventDefault();
		runCommand(key === "y" || event.shiftKey ? "redo" : "undo");
		return true;
	}

	function setScope(scope: SearchScope) {
		if (scope === "selection") {
			const ids = (canvasStore.activeCanvas?.selectedBlocks || []).map((block: Block) => block.blockId);
			if (!ids.length) return;
			state.scopeBlockIds.value = ids;
		}
		state.scope.value = scope;
	}

	// what a replace changes is indexed while it runs; run() carries the exclusions once it has the ops
	watch(searched, () => {
		if (!replacing.value) carryExclusions();
	});

	watch(searched, () => {
		if (pendingIndex === null) return;
		const current = rows.value;
		const row = current[Math.min(pendingIndex, current.length - 1)];
		pendingIndex = null;
		if (row) focusRow(row);
	});

	return {
		open,
		openBlock,
		step,
		replaceAll,
		replaceOnly,
		replaceBlock,
		replaceCurrent,
		undoReplaceKey,
		stopTextEditing,
		setScope,
		replacing,
	};
}

function useOverviewSearch(state: SearchState) {
	const { find, options, filter, showReplace, suggestToken, canReplace, replaceFocusRequests } = state;

	// an exact search for the item: the options and filter that find just the uses it counted
	function searchFor(item: OverviewItem, section: OverviewSectionId) {
		if (typeof item.query === "string") {
			find.text = item.query;
			find.token = null;
		} else {
			find.token = item.query.token;
		}
		const { wholeValue = [], ...itemOptions } = item.options;
		Object.assign(
			options,
			{ regex: false, wholeWord: false, matchCase: false, wholeUrl: false },
			itemOptions,
		);
		options.wholeValue = [...wholeValue];
		filter.kinds = [...(item.filter.kinds || [])];
		filter.properties = [...(item.filter.properties || [])];
		filter.property = "";
		suggestToken.value = section === "colors";
		if (!canReplace.value) return;
		showReplace.value = true;
		replaceFocusRequests.value++;
	}

	return { searchFor };
}

function useSearch() {
	const state = useSearchState();
	const list = useMatchList(state);
	const actions = useSearchActions(state, list);
	const overviewSearch = useOverviewSearch(state);
	const { find, replace, options } = state;

	// a different search starts over: exclusions, collapsed blocks and the current match no longer apply
	const searchTerms = () => [
		find.text,
		find.token,
		options.matchCase,
		options.wholeWord,
		options.regex,
		options.wholeValue.join(),
		options.wholeUrl,
	];
	watch([searchTerms, state.fieldFilter, state.scope], () => {
		state.excluded.value = new Exclusions();
		state.collapsed.value = new Set();
		state.currentKey.value = null;
		state.resultWindow.value = { start: 0, end: PAGE_SIZE };
		state.searchGeneration.value++;
	});
	watch([() => find.text, () => find.token, () => replace.text, () => replace.token], () => {
		state.replacedSinceEdit.value = false;
	});
	// the blocks a selection scope captured belong to the page or component it was set on
	watch(
		() => state.live.source.value?.document.id,
		(id, previous) => {
			if (previous && id !== previous && state.scope.value === "selection") state.scope.value = "page";
		},
	);

	return { ...state, ...list, ...actions, ...overviewSearch, focusRequests };
}

export type Search = ReturnType<typeof useSearch>;

const SearchKey: InjectionKey<Search> = Symbol("search");

export function provideSearch() {
	const search = useSearch();
	provide(SearchKey, search);
	return search;
}

export function injectSearch() {
	return inject(SearchKey)!;
}
