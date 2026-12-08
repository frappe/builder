<template>
	<div class="flex h-full flex-col" @focusin="stopTextEditing">
		<div class="flex shrink-0 flex-col gap-2 border-b border-outline-gray-1 p-3">
			<SearchFindRow />
			<SearchReplaceRow />
			<SearchScope />
			<SearchFilterChips />
		</div>
		<SearchSummary v-if="!query.isEmpty && matchCount" class="shrink-0 border-b border-outline-gray-1" />
		<div class="min-h-0 flex-1 overflow-y-auto">
			<SearchPagesStatus />
			<template v-if="!query.error">
				<SearchOverview v-if="query.isEmpty" />
				<SearchResultList v-else />
			</template>
		</div>
	</div>
</template>
<script setup lang="ts">
import useCanvasStore from "@/stores/canvasStore";
import { onUnmounted, watch } from "vue";
import SearchFilterChips from "./SearchFilterChips.vue";
import SearchFindRow from "./SearchFindRow.vue";
import SearchOverview from "./SearchOverview.vue";
import SearchPagesStatus from "./SearchPagesStatus.vue";
import SearchReplaceRow from "./SearchReplaceRow.vue";
import SearchResultList from "./SearchResultList.vue";
import SearchScope from "./SearchScope.vue";
import SearchSummary from "./SearchSummary.vue";
import { provideSearch } from "./useSearch";

const canvasStore = useCanvasStore();
const { query, matchCount, isOpen, stopTextEditing } = provideSearch();

// the tab can close while a result is hovered, and the canvas would keep pointing at its block
const clearHover = () => canvasStore.activeCanvas?.setHoveredBlock(null);
watch(isOpen, (open) => open || clearHover());
onUnmounted(clearHover);
</script>
