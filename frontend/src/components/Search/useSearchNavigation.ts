import type BuilderCanvas from "@/components/BuilderCanvas.vue";
import useCanvasStore from "@/stores/canvasStore";
import useComponentStore from "@/stores/componentStore";
import usePageStore from "@/stores/pageStore";
import type { BreakpointConfig } from "@/types/Builder/BuilderCanvas";
import type { Breakpoint } from "@/utils/search";
import { until } from "@vueuse/core";
import { useRouter } from "vue-router";
import type { MatchRow } from "./searchGroups";
import type { SearchSource } from "./searchSource";

type Canvas = InstanceType<typeof BuilderCanvas>;

const LOAD_TIMEOUT = 15000;

// a hidden breakpoint is shown first, as clicking it in the canvas header does
function showBreakpoint(canvas: Canvas, device: Breakpoint) {
	const breakpoint = canvas.canvasProps.breakpoints.find(
		(config: BreakpointConfig) => config.device === device,
	);
	if (breakpoint && !breakpoint.visible) {
		breakpoint.visible = true;
		breakpoint.renderedOnce = true;
	}
	canvas.setActiveBreakpoint(device);
}

/** Takes a match to its block: on this canvas, or on the page or component it lives in. */
export function useSearchNavigation() {
	const canvasStore = useCanvasStore();
	const pageStore = usePageStore();
	const componentStore = useComponentStore();
	const router = useRouter();
	// read through a function: after an await, the mode may no longer be what was checked
	const isEditingPage = () => canvasStore.editingMode === "page";

	function revealOnCanvas(blockId: string, breakpoint?: Breakpoint) {
		const canvas = canvasStore.activeCanvas;
		const block = canvas?.findBlock(blockId);
		if (!canvas || !block) return;
		if (breakpoint) showBreakpoint(canvas, breakpoint);
		canvasStore.selectBlock(block, null, true, true);
	}

	// false when the user kept an unsaved component open
	async function leaveFragment(unlessComponent?: string) {
		if (canvasStore.editingMode !== "fragment" || canvasStore.fragmentData.fragmentId === unlessComponent) {
			return true;
		}
		await canvasStore.exitFragmentMode();
		return isEditingPage();
	}

	async function openPage(page: string) {
		if (!(await leaveFragment())) return false;
		if (pageStore.activePage?.name !== page) await router.push({ name: "builder", params: { pageId: page } });
		return until(() => pageStore.activePage?.name === page && !pageStore.settingPage).toBe(true, {
			timeout: LOAD_TIMEOUT,
		});
	}

	async function openComponent(component: string) {
		const isOpen = () => canvasStore.fragmentData.fragmentId === component;
		if (!(await leaveFragment(component))) return false;
		if (!isOpen()) await componentStore.editComponent(null, component);
		return isOpen();
	}

	const openSource = (source: SearchSource) =>
		source.kind === "page" ? openPage(source.name) : openComponent(source.name);

	async function reveal({ source, blockId, match }: MatchRow) {
		if (!source.isLive && !(await openSource(source))) return;
		// another page or component swaps its canvas in after it loads
		const found = await until(() => Boolean(canvasStore.activeCanvas?.findBlock(blockId))).toBe(true, {
			timeout: LOAD_TIMEOUT,
		});
		if (found) revealOnCanvas(blockId, match.field.breakpoint);
	}

	return { reveal };
}
