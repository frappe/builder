<template>
	<div class="fixed inset-0 z-[9999] flex flex-col bg-surface-base">
		<div class="flex items-center gap-2 border-b px-2 py-2">
			<Button
				variant="ghost"
				icon="lucide-arrow-left"
				:tooltip="__('All Pages')"
				@click="router.push({ name: 'home' })" />
			<span class="truncate text-base font-medium text-ink-gray-9">
				{{ pageStore.activePage?.page_title || __("My Page") }}
			</span>
			<span class="ml-auto shrink-0 pr-1 text-base text-ink-gray-5">
				{{ __("Edit on a larger screen") }}
			</span>
		</div>
		<iframe v-if="previewURL" :src="previewURL" class="w-full flex-1" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import router from "@/router";
import useBuilderStore from "@/stores/builderStore";
import usePageStore from "@/stores/pageStore";
import { Button } from "frappe-ui";
import { computed } from "vue";

const builderStore = useBuilderStore();
const pageStore = usePageStore();

const previewURL = computed(() => {
	const pageName = pageStore.activePage?.name;
	if (!pageName) return "";
	return pageStore.getPreviewURL(pageName, builderStore.canvasDarkMode);
});
</script>
