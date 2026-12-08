import useCanvasStore from "@/stores/canvasStore";
import usePageStore from "@/stores/pageStore";
import { getErrorMessage } from "@/utils/helpers";
import { call } from "frappe-ui";
import { computed, ref, shallowRef, unref, watch } from "vue";
import { SearchSource, type RemoteComponent, type RemotePage } from "./searchSource";

interface RemoteDocuments {
	pages: RemotePage[];
	components: RemoteComponent[];
	truncated: boolean;
}

// one term's answer, its documents already indexed
interface RemoteResult {
	sources: SearchSource[];
	pageCount: number;
	truncated: boolean;
	// narrowed to documents containing the term, rather than every document
	filtered: boolean;
}

interface LiveOptions {
	isOpen: () => boolean;
	scopeBlockIds: () => string[] | undefined;
}

interface RemoteOptions {
	enabled: () => boolean;
	contains: () => string | null;
}

// each term's answer holds up to hundreds of page trees, so only the latest few are kept
const MAX_TERMS = 10;

export function useLiveSource({ isOpen, scopeBlockIds }: LiveOptions) {
	const canvasStore = useCanvasStore();
	const pageStore = usePageStore();
	const source = shallowRef<SearchSource | null>(null);

	const isFragment = () => canvasStore.editingMode === "fragment";
	const liveRoot = () => canvasStore.activeCanvas?.getRootBlock();
	const latestEdit = () => unref(canvasStore.activeCanvas?.history?.undoStack)?.[0];
	// leaving text editing commits the typing as its own step
	const editing = () => canvasStore.editableBlock;

	function documentOptions() {
		const fragment = canvasStore.fragmentData;
		const page = pageStore.activePage;
		const name = (isFragment() ? fragment.fragmentId : page?.name) || "live";
		// an open component keeps the id it has among other pages' results, so its keys carry over
		const isComponent = isFragment() && fragment.fragmentType === "component";
		return {
			name,
			id: isComponent ? SearchSource.componentId(name) : name,
			title: (isFragment() ? fragment.fragmentName : page?.page_title) || "",
			scope: scopeBlockIds(),
		};
	}

	function index() {
		const root = liveRoot();
		if (!root) {
			source.value = null;
			return;
		}
		const { name, ...options } = documentOptions();
		const live = SearchSource.live(root, name, options);
		// read here, outside any computed, so indexing doesn't subscribe to each block's component
		live.document.fields();
		source.value = live;
	}

	// matching runs per keystroke over this index, so it's rebuilt only when the canvas or scope changes
	watch(
		[isOpen, liveRoot, latestEdit, editing, scopeBlockIds, isFragment],
		() => {
			if (isOpen()) index();
		},
		{ immediate: true },
	);

	return { source, isFragment };
}

export function useRemoteSources({ enabled, contains }: RemoteOptions) {
	const canvasStore = useCanvasStore();
	const pageStore = usePageStore();
	// least recently used first
	const results = new Map<string, Promise<RemoteResult>>();
	// one indexed source per document, replaced when a newer version arrives
	const built = new Map<string, { modified?: string; source: SearchSource }>();
	const result = shallowRef<RemoteResult | null>(null);
	const loading = ref(false);
	const error = ref<string | null>(null);
	let latestRequest = 0;

	// the open page is searched on its canvas; while a component is open, the page comes from the server
	const excludePage = () => (canvasStore.editingMode === "page" ? pageStore.activePage?.name : undefined);

	function versioned(key: string, modified: string | undefined, create: () => SearchSource) {
		const known = built.get(key);
		if (known && known.modified === modified) return known.source;
		const source = create();
		built.set(key, { modified, source });
		return source;
	}

	function toResult(response: RemoteDocuments, filtered: boolean): RemoteResult {
		const pages = response.pages.map((page) =>
			versioned(`page|${page.name}`, page.modified, () => SearchSource.page(page)),
		);
		const components = response.components.map((component) =>
			versioned(`component|${component.name}`, component.modified, () => SearchSource.component(component)),
		);
		return {
			sources: [...pages, ...components],
			pageCount: pages.length,
			truncated: response.truncated,
			filtered,
		};
	}

	function request(params: { contains: string | null; exclude_page?: string }) {
		const key = JSON.stringify(params);
		let pending = results.get(key);
		results.delete(key);
		if (!pending) {
			const fetched = call<RemoteDocuments>("builder.search.get_search_documents", params).then((response) =>
				toResult(response, Boolean(params.contains)),
			);
			fetched.catch(() => results.get(key) === fetched && results.delete(key));
			pending = fetched;
		}
		results.set(key, pending);
		if (results.size > MAX_TERMS) results.delete(results.keys().next().value!);
		return pending;
	}

	async function load() {
		if (!enabled()) return;
		const requestId = ++latestRequest;
		loading.value = true;
		error.value = null;
		try {
			const response = await request({ contains: contains(), exclude_page: excludePage() });
			if (requestId === latestRequest) result.value = response;
		} catch (failure) {
			if (requestId === latestRequest) error.value = getErrorMessage(failure);
		} finally {
			if (requestId === latestRequest) loading.value = false;
		}
	}

	function refresh() {
		results.clear();
		built.clear();
		return load();
	}

	const sources = computed(() => result.value?.sources ?? []);
	const pageCount = computed(() => result.value?.pageCount ?? 0);
	const truncated = computed(() => Boolean(result.value?.truncated));
	const filtered = computed(() => Boolean(result.value?.filtered));

	// the page or component just left may have been edited on its canvas, so what the server sent while it was open is out of date
	watch(excludePage, () => results.clear());
	// the term is debounced by the caller, so a change here is worth a request right away
	watch([enabled, contains, excludePage], load);

	return { sources, loading, error, truncated, filtered, pageCount, refresh };
}
