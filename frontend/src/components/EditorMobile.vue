<template>
	<div ref="container" class="pointer-events-none fixed inset-0 z-20">
		<PreviewFloatingToolbar
			class="pointer-events-auto"
			:container="container"
			:actions="toolbarActions"
			pinned />
	</div>
	<BottomSheet
		:open="builderStore.showBlockProperties && Boolean(selectedBlock)"
		@update:open="(open: boolean) => (builderStore.showBlockProperties = open)">
		<SheetHeader :title="__('Edit Block')" />
		<BlockProperties class="px-4" />
	</BottomSheet>
	<!-- the left panel's tabs, one at a time -->
	<!-- not dismissible under the block menu, which a long press on a layer opens as a sheet on top -->
	<BottomSheet
		:open="Boolean(openTab)"
		:dismissible="!builderStore.blockContextMenu?.isVisible"
		@update:open="(open: boolean) => !open && (openTabName = null)">
		<!-- Bob's panel has its own header, with the chat's title and buttons -->
		<SheetHeader v-if="openTab && openTab.name !== 'Chat'" :title="openTab.label" />
		<div v-if="openTab?.component" class="h-[75dvh]">
			<component :is="openTab.component" v-bind="openTab.props?.()" />
		</div>
	</BottomSheet>
	<TokenManager v-model="builderStore.showTokenManager" />
	<FloatingTopBar @back="router.push({ name: 'home' })" />
</template>
<script setup lang="ts">
import BlockProperties from "@/components/BlockProperties.vue";
import SheetHeader from "@/components/SheetHeader.vue";
import FloatingTopBar from "@/components/FloatingTopBar.vue";
import type BuilderCanvas from "@/components/BuilderCanvas.vue";
import { leftPanelTabs } from "@/components/LeftPanelTabs";
import TokenManager from "@/components/Modals/TokenManager.vue";
import PreviewFloatingToolbar from "@/components/PreviewFloatingToolbar.vue";
import useBuilderStore from "@/stores/builderStore";
import { __ } from "@/translation";
import { BottomSheet } from "frappe-ui";
import { computed, inject, onUnmounted, ref, Ref } from "vue";
import { useRoute, useRouter } from "vue-router";

const builderStore = useBuilderStore();
const route = useRoute();
const router = useRouter();
const pageCanvas = inject("pageCanvas") as Ref<InstanceType<typeof BuilderCanvas> | null>;
const container = ref<HTMLElement | null>(null);

const selectedBlock = computed(() => pageCanvas.value?.selectedBlocks[0] ?? null);
const openTabName = ref<string | null>(null);
const openTab = computed(() => leftPanelTabs.visible.value.find((tab) => tab.name === openTabName.value));

// the editor opens from the preview on a phone, so going back keeps the history short
const showPreview = () => {
	const back = window.history.state?.back;
	if (back && router.resolve(back).name === "preview") return router.back();
	router.push({ name: "preview", params: { pageId: route.params.pageId } });
};

const toolbarActions = computed(() => [
	{ icon: "lucide-eye", label: __("Preview"), onClick: showPreview },
	...leftPanelTabs.visible.value.map((tab) => ({
		icon: tab.icon,
		label: tab.label,
		active: tab.isActive?.() ?? openTabName.value === tab.name,
		onClick: () => (tab.action ? tab.action() : (openTabName.value = tab.name)),
	})),
]);

onUnmounted(() => {
	builderStore.showTokenManager = false;
	builderStore.showBlockProperties = false;
});
</script>
