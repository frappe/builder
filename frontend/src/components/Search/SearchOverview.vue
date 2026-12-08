<template>
	<div class="flex flex-col px-2 pb-3 pt-1">
		<p v-if="!overview.length && !loadingOthers" class="px-2 py-8 text-center text-sm text-ink-gray-5">
			{{ __("Nothing to list here yet") }}
		</p>
		<section v-for="section in overview" :key="section.id">
			<button
				type="button"
				class="flex h-7 w-full items-center gap-1.5 rounded-4 px-1 text-sm font-medium text-ink-gray-8 hover:bg-surface-gray-2"
				:aria-expanded="!collapsed.has(section.id)"
				@click="toggle(section.id)">
				<span
					:class="[
						collapsed.has(section.id) ? 'lucide-chevron-right' : 'lucide-chevron-down',
						'size-3 text-ink-gray-4',
					]"
					aria-hidden="true" />
				{{ section.label }}
				<span class="ml-auto text-xs font-normal text-ink-gray-5">{{ section.items.length }}</span>
			</button>
			<div v-if="!collapsed.has(section.id)" class="pb-1 pl-3">
				<SearchOverviewItem
					v-for="item in itemsOf(section)"
					:key="item.value"
					:item="item"
					:section="section.id"
					@pick="searchFor(item, section.id)" />
				<button
					v-if="section.items.length > itemsOf(section).length"
					type="button"
					class="h-6 px-1.5 text-sm text-ink-gray-5 hover:text-ink-gray-8"
					@click="expanded.add(section.id)">
					{{ __("Show all {0}", [section.items.length]) }}
				</button>
			</div>
		</section>
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import type { OverviewSection, OverviewSectionId } from "@/utils/search";
import { computed, reactive } from "vue";
import SearchOverviewItem from "./SearchOverviewItem.vue";
import { injectSearch } from "./useSearch";

const ITEMS_PER_SECTION = 8;

const { overview, scope, remote, searchFor } = injectSearch();

const collapsed = reactive(new Set<OverviewSectionId>());
const expanded = reactive(new Set<OverviewSectionId>());

const loadingOthers = computed(() => scope.value === "all" && remote.loading.value);

const itemsOf = (section: OverviewSection) =>
	expanded.has(section.id) ? section.items : section.items.slice(0, ITEMS_PER_SECTION);

function toggle(id: OverviewSectionId) {
	if (!collapsed.delete(id)) collapsed.add(id);
}
</script>
