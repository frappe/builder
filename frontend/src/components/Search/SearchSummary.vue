<template>
	<div class="flex min-h-8 items-center gap-2 px-3 py-1 text-sm text-ink-gray-5">
		<div class="flex min-w-0 flex-1 flex-col">
			<span>{{ summary }}</span>
			<span v-if="excludedCount" class="flex items-center gap-1.5 text-xs">
				{{ __("{0} excluded", [excludedCount]) }}
				<span aria-hidden="true">·</span>
				<button
					type="button"
					class="text-ink-gray-7 hover:text-ink-gray-9 hover:underline"
					@click="includeAll">
					{{ __("Include all") }}
				</button>
			</span>
			<span v-if="excludedForEdits" class="truncate text-xs" :title="editedNote">{{ editedNote }}</span>
		</div>
		<Button
			variant="ghost"
			:icon="allCollapsed ? 'lucide-chevrons-up-down' : 'lucide-chevrons-down-up'"
			:label="allCollapsed ? __('Expand all') : __('Collapse all')"
			:tooltip="allCollapsed ? __('Expand all') : __('Collapse all')"
			@click="toggleAllCollapsed" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { computed } from "vue";
import { injectSearch } from "./useSearch";

const {
	matchCount,
	blockCount,
	groups,
	scope,
	excludedCount,
	excludedForEdits,
	allCollapsed,
	includeAll,
	toggleAllCollapsed,
} = injectSearch();

const editedNote = __("Matches in edited fields stay excluded");

const pageCount = computed(() => groups.value.filter((group) => group.source.kind !== "component").length);

const summary = computed(() => {
	const matches = matchCount.value;
	const blocks = blockCount.value;
	if (scope.value === "all" && pageCount.value > 1) {
		return __("{0} matches in {1} blocks on {2} pages", [matches, blocks, pageCount.value]);
	}
	if (matches === 1) return __("1 match");
	if (blocks === 1) return __("{0} matches in 1 block", [matches]);
	return __("{0} matches in {1} blocks", [matches, blocks]);
});
</script>
