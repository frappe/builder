<template>
	<div
		v-if="builderStore.isSmallScreen"
		class="fixed inset-0 z-[9999] grid place-content-center gap-4 bg-surface-base text-ink-gray-9">
		<img src="/builder_logo.png" alt="logo" class="h-10" />
		<div class="flex flex-col">
			<h1 class="text-p-2xl-semibold">{{ __("Screen too small") }}</h1>
			<p class="text-p-base">{{ __("Please switch to a larger screen to edit") }}</p>
		</div>
	</div>
	<div
		v-show="!builderStore.isSmallScreen"
		class="page-builder relative h-screen overflow-hidden bg-surface-gray-1">
		<!-- Canvas layer (bottom) - comes first in DOM -->
		<BuilderCanvas
			ref="fragmentCanvas"
			:key="canvasStore.fragmentData.block?.blockId"
			v-if="canvasStore.editingMode === 'fragment' && canvasStore.fragmentData.block"
			:block-data="canvasStore.fragmentData.block"
			:canvas-styles="{
				width: (canvasStore.fragmentData.block.getStyle('width') + '').endsWith('px') ? '!fit-content' : null,
				padding: '40px',
			}"
			:style="{
				top: 'var(--toolbar-height)',
				left: `${
					builderStore.showLeftPanel
						? builderStore.builderLayout.leftPanelWidth + builderStore.builderLayout.optionsPanelWidth
						: 0
				}px`,
				right: `${builderStore.showRightPanel ? builderStore.builderLayout.rightPanelWidth : 0}px`,
			}"
			class="canvas-container absolute bottom-0 flex justify-center overflow-hidden bg-surface-gray-2 p-10">
			<template v-slot:header>
				<div class="flex items-center justify-between bg-surface-base p-2 text-sm text-ink-gray-8 shadow-sm">
					<div class="flex items-center gap-1 pl-2 text-xs">
						<a @click="canvasStore.exitFragmentMode" class="cursor-pointer">{{ __("Page") }}</a>
						<span class="lucide-chevron-right h-3 w-3" aria-hidden="true" />
						<span class="flex items-center gap-2">
							{{ canvasStore.fragmentData.fragmentName }}
							<a
								@click="pageListDialog = true"
								class="cursor-pointer text-ink-gray-4 underline"
								v-if="canvasStore.fragmentData.showUsageCount">
								{{ usageMessage }}
							</a>
						</span>
					</div>
					<Button variant="solid" class="text-xs" @click="saveAndExitFragmentMode">
						{{ canvasStore.fragmentData.saveActionLabel || __("Save") }}
					</Button>
				</div>
			</template>
		</BuilderCanvas>
		<BuilderCanvas
			v-show="canvasStore.editingMode === 'page'"
			ref="pageCanvas"
			v-if="pageStore.pageBlocks[0]"
			:block-data="pageStore.pageBlocks[0]"
			:canvas-styles="{
				minHeight: '1000px',
			}"
			:style="{
				top: 'var(--toolbar-height)',
				left: `${
					builderStore.showLeftPanel
						? builderStore.builderLayout.leftPanelWidth + builderStore.builderLayout.optionsPanelWidth
						: 0
				}px`,
				right: `${builderStore.showRightPanel ? builderStore.builderLayout.rightPanelWidth : 0}px`,
			}"
			class="canvas-container absolute bottom-0 flex justify-center overflow-hidden bg-surface-gray-1 p-10"></BuilderCanvas>

		<!-- Panels layer (middle) - comes after canvas in DOM -->
		<BuilderLeftPanel
			v-show="builderStore.showLeftPanel"
			data-panel="left"
			class="absolute bottom-0 left-0 top-[var(--toolbar-height)] w-fit border-r-[1px] border-outline-gray-2 bg-surface-base dark:border-outline-gray-1"></BuilderLeftPanel>
		<BuilderRightPanel
			v-show="builderStore.showRightPanel"
			data-panel="right"
			class="no-scrollbar absolute bottom-0 right-0 top-[var(--toolbar-height)] overflow-auto border-l-[1px] border-outline-gray-2 bg-surface-base dark:border-outline-gray-1"></BuilderRightPanel>

		<!-- Toolbar layer (top) - comes last in DOM -->
		<BuilderToolbar data-panel="toolbar" class="absolute left-0 right-0 top-0"></BuilderToolbar>
	</div>
	<PageListModal v-model="pageListDialog" :pages="componentUsedInPages"></PageListModal>
	<Dialog
		v-model="canvasStore.showEditorDialog"
		class="overscroll-none"
		:isDirty="expandedEditor?.isDirty"
		title="HTML"
		size="7xl">
		<template #default>
			<CodeEditor
				:modelValue="getExpandedEditorContent()"
				ref="expandedEditor"
				:type="expandedEditorOptions.type"
				height="68vh"
				:label="expandedEditorOptions.label"
				:showLineNumbers="true"
				:showSaveButton="true"
				@save="saveExpandedEditorContent"
				required />
		</template>
	</Dialog>
	<BlockContextMenu ref="blockContextMenu"></BlockContextMenu>
	<BuilderCommandPalette ref="commandPalette" />
	<KeyboardShortcutsDialog v-model:open="builderStore.shortcutsModalOpen" />
	<TemplatesDialog />
</template>

<script setup lang="ts">
import { __ } from "@/translation";
import BlockContextMenu from "@/components/BlockContextMenu.vue";
import BuilderCanvas from "@/components/BuilderCanvas.vue";
import BuilderCommandPalette from "@/components/BuilderCommandPalette.vue";
import BuilderLeftPanel from "@/components/BuilderLeftPanel.vue";
import BuilderRightPanel from "@/components/BuilderRightPanel.vue";
import BuilderToolbar from "@/components/BuilderToolbar.vue";
import type { PageCanvas } from "@/components/ai/toolDispatch";
import { installEditorDemo } from "@/components/EditorDemo";
import Dialog from "@/components/Controls/Dialog.vue";
import PageListModal from "@/components/Modals/PageListModal.vue";
import TemplatesDialog from "@/components/Templates/TemplatesDialog.vue";
import builderTokens from "@/data/builderToken";
import { webPages } from "@/data/webPage";
import { sessionUser } from "@/router";
import useBuilderStore from "@/stores/builderStore";
import useCanvasStore from "@/stores/canvasStore";
import usePageStore from "@/stores/pageStore";
import { BuilderPage } from "@/types/doctypes";
import { getUsersInfo } from "@/usersInfo";
import { editorDemo } from "@/utils/editorDemo";
import blockController from "@/utils/blockController";
import { offerPendingAssetImport } from "@/utils/builderBlockCopyPaste";
import componentController from "@/utils/componentController.js";
import { getErrorMessage, getPageUsageMessage } from "@/utils/helpers";
import { insertBlankPage } from "@/utils/pageActions";
import { blockLabel, shareScreen } from "@/utils/sharedScreen";
import { useBuilderEvents } from "@/utils/useBuilderEvents";
import { useBuilderToken } from "@/utils/useBuilderToken";
import { useDebounceFn } from "@vueuse/core";
import { createResource, KeyboardShortcutsDialog, toast, useKeyboardShortcut } from "frappe-ui";
import {
	computed,
	inject,
	onActivated,
	onDeactivated,
	onMounted,
	provide,
	ref,
	watch,
	watchEffect,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import CodeEditor from "../components/Controls/CodeEditor.vue";
import { prefetchBuilderSettings, prefetchTemplateGallery } from "@/utils/prefetch";

const expandedEditor = ref<null | InstanceType<typeof CodeEditor>>(null);

const route = useRoute();
const router = useRouter();
const builderStore = useBuilderStore();
const pageStore = usePageStore();
const canvasStore = useCanvasStore();
const usageCount = ref(0);
const componentUsedInPages = ref<BuilderPage[]>([]);
const pageListDialog = ref(false);
const blockContextMenu = ref<InstanceType<typeof BlockContextMenu> | null>(null);

// a selection inside a component being edited is not on the page
shareScreen(
	() => `page:${route.params.pageId}`,
	() => ({
		selected_blocks:
			canvasStore.editingMode === "page"
				? (canvasStore.activeCanvas?.selectedBlocks || []).map((block) => ({
						id: block.blockId,
						label: blockLabel(block),
					}))
				: [],
		canvas_theme: builderStore.canvasDarkMode ? "dark" : "light",
		breakpoint: canvasStore.activeCanvas?.activeBreakpoint || "desktop",
		route_variables: pageStore.routeVariables,
		editing_fragment:
			canvasStore.editingMode === "fragment"
				? {
						type: canvasStore.fragmentData.fragmentType,
						name: canvasStore.fragmentData.fragmentName,
						id: canvasStore.fragmentData.fragmentId,
					}
				: null,
	}),
);

watch(
	[
		() => canvasStore.editableBlock,
		() => pageStore.activePage?.is_standard,
		() => pageStore.activePage?.is_template,
		() => canvasStore.versionPreviewBlock,
		() => builderStore.isSiteInReadOnlyMode,
	],
	() => {
		const previewing = Boolean(canvasStore.versionPreviewBlock);
		const isProtected =
			(Boolean(pageStore.activePage?.is_standard) ||
				Boolean(pageStore.activePage?.is_template && pageStore.activePage?.template_group)) &&
			!window.is_developer_mode;
		builderStore.toggleReadOnlyMode(
			builderStore.isSiteInReadOnlyMode ||
				(canvasStore.editingMode === "page" && (previewing || isProtected)),
		);
	},
	{ immediate: true },
);

declare global {
	interface Window {
		blockController: typeof blockController;
	}
}

window.blockController = blockController;

// App provides it, so Bob's panel outside the editor edits this canvas too
const pageCanvas = inject<PageCanvas>("pageCanvas")!;
const fragmentCanvas = ref<InstanceType<typeof BuilderCanvas> | null>(null);

provide("fragmentCanvas", fragmentCanvas);
if (editorDemo) {
	installEditorDemo();
}
useBuilderEvents(pageCanvas, fragmentCanvas, saveAndExitFragmentMode, route, router);

useKeyboardShortcut([
	{
		combo: "Space",
		description: __("Hold for Move Mode"),
		group: __("Tools"),
		onHold: () => {
			if (!canvasStore.editableBlock) {
				builderStore.mode = "move";
			}
		},
		// on release, revert back to last mode
		onRelease: () => {
			if (builderStore.mode === "move") {
				builderStore.mode = builderStore.lastMode !== "move" ? builderStore.lastMode : "select";
			}
		},
		preventDefault: true,
	},
]);

async function saveAndExitFragmentMode(e: Event) {
	if (canvasStore.fragmentData.fragmentType === "component") {
		componentController.applyComponentDoc();
	}
	await canvasStore.fragmentData.saveAction?.(fragmentCanvas.value?.getRootBlock());
	fragmentCanvas.value?.toggleDirty(false);
	canvasStore.exitFragmentMode(e);
}

let expandedEditorOptions = computed(() => {
	let title, label;
	let type: "HTML" | "JavaScript" | "CSS" = "HTML";
	if (canvasStore.editingContentType === "html") {
		title = __("HTML");
		label = __("Edit HTML");
	} else if (canvasStore.editingContentType === "js") {
		title = __("Block Client Script");
		label = __("Edit Block Client Script");
		type = "JavaScript";
	} else if (canvasStore.editingContentType === "css") {
		title = __("CSS");
		label = __("Edit CSS");
		type = "CSS";
	}
	return { title, label, type };
});

function getExpandedEditorContent() {
	if (canvasStore.editingContentType === "html") {
		return canvasStore.editableBlock?.getInnerHTML();
	}
}

async function saveExpandedEditorContent(val: string) {
	if (canvasStore.editingContentType === "html") {
		canvasStore.editableBlock?.setInnerHTML(val);
	}
	canvasStore.showEditorDialog = false;
}

type RealtimeUpdate = { doctype: string; name: string };
const { syncToken } = useBuilderToken();
const isPageClientScript = (name: string) =>
	pageStore.activePageScripts.some((script) => script.name === name);
const syncOutsideChange = ({ doctype, name }: RealtimeUpdate) => {
	if (doctype === "Builder Token") syncToken(name);
	if (doctype === "Builder Client Script" && isPageClientScript(name)) pageStore.reloadPageClientScripts();
};
const reloadOutsidePageSave = ({ doctype, name }: RealtimeUpdate) => {
	if (doctype === "Builder Page" && name === pageStore.activePage?.name) pageStore.reloadIfChangedOutside();
};

onActivated(async () => {
	// tokens saved while the editor was hidden sent events no one listened to
	if (builderTokens.list.fetched) builderTokens.reload();
	builderStore.realtime.doctype_subscribe("Builder Token");
	builderStore.realtime.doctype_subscribe("Builder Client Script");
	builderStore.realtime.on("list_update", syncOutsideChange);
	builderStore.realtime.on("doc_update", reloadOutsidePageSave);
	builderStore.realtime.on("doc_viewers", async (data: { users: [] }) => {
		builderStore.viewers = await getUsersInfo(
			data.users.filter((user: string) => user !== sessionUser.value),
		);
	});
	builderStore.realtime.doc_subscribe("Builder Page", route.params.pageId as string);
	builderStore.realtime.doc_open("Builder Page", route.params.pageId as string);
	// a preview selects the page but does not load its canvas
	if (route.params.pageId === pageStore.selectedPage && pageStore.pageBlocks.length) {
		return;
	}
	if (!webPages.data) {
		await webPages.fetchOne.submit(route.params.pageId as string);
	}
	if (route.params.pageId && route.params.pageId !== "new") {
		await pageStore.setPage(route.params.pageId as string, true, route.query);
		offerPendingAssetImport(route.params.pageId as string);
	}
});

// In-editor navigation to ANOTHER page (the build pill's "View"/"Go back" links):
// the component is reused, so onActivated never refires — swap the page here or
// the URL changes while the canvas keeps showing the previous page.
watch(
	() => route.params.pageId,
	(pageId, oldPageId) => {
		if (!pageId || pageId === "new" || pageId === pageStore.selectedPage) return;
		if (oldPageId && oldPageId !== "new") {
			builderStore.realtime.doc_close("Builder Page", oldPageId as string);
		}
		builderStore.realtime.doc_subscribe("Builder Page", pageId as string);
		builderStore.realtime.doc_open("Builder Page", pageId as string);
		pageStore.setPage(pageId as string, true, route.query);
	},
);

// A link to the page already on the canvas, such as Bob's show_screen with ?slug=, only changes the
// query: preview the page with its values, as a fresh load of that link does.
watch(
	() => route.query,
	(query) => {
		const pageId = route.params.pageId;
		if (route.name !== "builder" || pageId !== pageStore.selectedPage || !Object.keys(query).length) return;
		pageStore.loadRouteVariables(pageId as string, query);
		pageStore.setPageData(pageStore.activePage as BuilderPage);
	},
);

watch(
	route,
	(to, from) => {
		if (to.name === "builder" && to.params.pageId === "new") {
			insertBlankPage((to.query.folder as string) || builderStore.activeFolder)
				.then((data: BuilderPage) => {
					router.push({ name: "builder", params: { pageId: data.name }, force: true });
					pageStore.setPage(data.name);
				})
				.catch((error) => {
					// "new" is no page: staying on it would leave the editor loading forever
					toast.error(__("Could not create page"), { description: getErrorMessage(error) });
					router.replace({ name: "home" });
				});
		}
	},
	{ immediate: true },
);

onDeactivated(() => {
	builderStore.realtime.doc_close("Builder Page", pageStore.activePage?.name as string);
	builderStore.realtime.off("doc_viewers", () => {});
	builderStore.realtime.off("list_update", syncOutsideChange);
	builderStore.realtime.off("doc_update", reloadOutsidePageSave);
	builderStore.realtime.doctype_unsubscribe("Builder Token");
	builderStore.realtime.doctype_unsubscribe("Builder Client Script");
	builderStore.viewers = [];
});

onMounted(() => {
	builderStore.blockContextMenu = blockContextMenu.value;
	if (!editorDemo) {
		prefetchBuilderSettings();
		prefetchTemplateGallery();
		pageStore.findDetachedPreview();
	}
});

watchEffect(() => {
	if (fragmentCanvas.value) {
		canvasStore.activeCanvas = fragmentCanvas.value;
	} else {
		canvasStore.activeCanvas = pageCanvas.value;
	}
});

// a save queued before one of Bob's server edits landed would write over the server's newer draft
const debouncedPageSave = useDebounceFn((aiEditEpoch: number) => {
	if (aiEditEpoch === builderStore.aiEditEpoch) return pageStore.savePage();
	// a save still in flight clears the flag itself when it lands
	if (!pageStore.saveId) pageStore.savingPage = false;
}, 300);

const usageMessage = computed(() => getPageUsageMessage(usageCount.value));

watch(
	() => pageCanvas.value?.block,
	() => {
		if (
			pageStore.selectedPage &&
			!pageStore.settingPage &&
			canvasStore.editingMode === "page" &&
			!builderStore.readOnlyMode &&
			!builderStore.aiBuildingCanvas &&
			!pageCanvas.value?.canvasProps?.settingCanvas
		) {
			pageStore.savingPage = true;
			debouncedPageSave(builderStore.aiEditEpoch);
		}
	},
	{
		deep: true,
	},
);

watch(
	() => canvasStore.showEditorDialog,
	(value) => {
		if (!value) {
			canvasStore.editableBlock = null;
		}
	},
);

watch(
	() => fragmentCanvas.value,
	(value) => {
		if (value && canvasStore.fragmentData.fragmentId && canvasStore.fragmentData.showUsageCount) {
			const usageCountResource = createResource({
				method: "POST",
				url: "builder.builder.doctype.builder_settings.builder_settings.get_component_usage_count",
				params: {
					component_id: canvasStore.fragmentData.fragmentId,
				},
				auto: true,
			});
			usageCountResource.promise?.then((res: { count: number; pages: BuilderPage[] }) => {
				usageCount.value = res.count;
				componentUsedInPages.value = res.pages;
			});
		}
	},
);
</script>

<style>
.page-builder {
	--toolbar-height: 3rem;
}
</style>
