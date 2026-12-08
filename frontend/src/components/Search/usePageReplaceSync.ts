import type BuilderCanvas from "@/components/BuilderCanvas.vue";
import useBuilderStore from "@/stores/builderStore";
import useCanvasStore from "@/stores/canvasStore";
import usePageStore from "@/stores/pageStore";
import { findBlockInTree } from "@/utils/block/tree";
import type { FieldOp } from "@/utils/search";
import { onActivated, onDeactivated, onUnmounted, watch, type Ref } from "vue";
import { applyLiveOps } from "./applyLiveOps";

const DOCTYPE = "Builder Page";

interface PageOpsEvent {
	page: string;
	ops: FieldOp[];
	// the page's modified before and after the write the ops describe
	modified_before?: string;
	modified_after?: string;
}

// JSON has no undefined: the server sends null for an absent value, and a null `new` means delete
const fromWire = (op: FieldOp): FieldOp => ({ ...op, old: op.old ?? undefined, new: op.new ?? undefined });

/**
 * Mirrors what builder.search writes to the open page from anywhere (a replace across
 * pages, or its undo), published to the page's doc room. Only an editor holding the tree
 * the ops were applied to mirrors them, and then it doesn't autosave: the server already
 * has that tree. An editor that is behind reloads the page instead, so it can't save its
 * older copy over the replace; one with a save on the way mirrors and saves again, so the
 * older copy can't be the last write.
 */
export function usePageReplaceSync(pageCanvas: Ref<InstanceType<typeof BuilderCanvas> | null>) {
	const builderStore = useBuilderStore();
	const canvasStore = useCanvasStore();
	const pageStore = usePageStore();
	// events that arrived while the page was loading: its fetch may have read the page before them
	const pending: PageOpsEvent[] = [];
	// a kept-alive editor stays subscribed while the user is elsewhere
	let active = true;
	// the page changed elsewhere while a component was open over it
	let behind = false;

	// set as soon as a page starts loading; activePage follows once it has
	const page = () => pageStore.selectedPage;

	// a version preview swaps the canvas root; the draft waits in draftRootBackup
	const draftRoot = () =>
		canvasStore.versionPreviewBlock ? canvasStore.draftRootBackup : pageCanvas.value?.getRootBlock();

	function receive(event: PageOpsEvent) {
		if (!active || !event?.page || event.page !== page() || !Array.isArray(event.ops)) return;
		if (pageStore.settingPage) pending.push(event);
		else mirror(event);
	}

	async function mirror(event: PageOpsEvent) {
		const modified = pageStore.activePage?.modified;
		// modified strings sort by time; this tree already has the write, or something newer
		if (modified && event.modified_after && modified >= event.modified_after) return;
		const saving = pageStore.savingPage;
		if (event.modified_before && modified !== event.modified_before && !saving) return reload();
		const root = draftRoot();
		if (!root) return;
		const findBlock = (blockId: string) => findBlockInTree(blockId, [root]);
		await applyLiveOps(pageCanvas.value?.history, findBlock, event.ops.map(fromWire));
		// the server holds this tree already; the autosave it queued would only rewrite it
		if (!saving) builderStore.aiEditEpoch++;
		if (pageStore.activePage && event.modified_after) pageStore.activePage.modified = event.modified_after;
	}

	// the page changed elsewhere after this editor loaded it; a component open over it stays
	// open, and the page reloads once it's closed
	function reload() {
		const name = page();
		behind = canvasStore.editingMode !== "page";
		if (name && !behind) pageStore.setPage(name, false);
	}

	// realtime.doc_subscribe() drops a call made within a second of another and skips a page
	// it thinks is joined, though the server forgets a socket's rooms when it reconnects
	function join() {
		const name = page();
		if (name) builderStore.realtime.emit("doc_subscribe", DOCTYPE, name);
	}

	builderStore.realtime.on("builder_page_ops", receive);
	builderStore.realtime.on("connect", join);
	// joined as the page starts loading, so a write that lands meanwhile still reaches it
	watch(
		page,
		(name, oldName) => {
			if (oldName) builderStore.realtime.doc_unsubscribe(DOCTYPE, oldName);
			pending.length = 0;
			behind = false;
			join();
		},
		{ immediate: true },
	);
	watch(
		() => canvasStore.editingMode,
		(mode) => {
			if (mode === "page" && behind) reload();
		},
	);
	// the old-value checks skip ops the loaded tree already has
	watch(
		() => pageStore.settingPage,
		(loading) => {
			if (!loading) pending.splice(0).forEach(receive);
		},
	);
	// the preview page leaves this room when it closes, and may share it with the editor
	onActivated(() => {
		active = true;
		join();
	});
	onDeactivated(() => (active = false));

	onUnmounted(() => {
		builderStore.realtime.off("builder_page_ops", receive);
		builderStore.realtime.off("connect", join);
	});
}
