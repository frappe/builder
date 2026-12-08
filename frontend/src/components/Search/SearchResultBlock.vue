<template>
	<div @mouseenter="highlight(block.blockId)" @mouseleave="highlight(null)">
		<div
			class="flex h-7 cursor-pointer items-center gap-1.5 rounded-4 px-1 hover:bg-surface-gray-2"
			:class="{ 'opacity-50': allExcluded }"
			@mouseenter="hoveredKey = block.key"
			@mouseleave="hoveredKey === block.key && (hoveredKey = null)"
			@click="openBlock(block)">
			<button
				type="button"
				class="grid size-4 shrink-0 place-items-center text-ink-gray-4 hover:text-ink-gray-7"
				:aria-label="collapsed ? __('Expand') : __('Collapse')"
				:aria-expanded="!collapsed"
				@click.stop="toggleCollapsed(block)">
				<span
					:class="[collapsed ? 'lucide-chevron-right' : 'lucide-chevron-down', 'size-3']"
					aria-hidden="true" />
			</button>
			<span
				:class="[block.source.blockIcon(block.blockId), 'size-3 shrink-0 text-ink-gray-5']"
				aria-hidden="true" />
			<span class="min-w-0 flex-1 truncate text-sm text-ink-gray-8">
				{{ block.source.document.describeBlock(block.blockId) }}
			</span>
			<!-- actions are mounted for the hovered header only: hundreds of rows each holding buttons slow typing -->
			<div v-if="replaceOpen && hovered" class="flex shrink-0 items-center">
				<Button
					v-if="replaceable"
					variant="ghost"
					size="xs"
					icon="lucide-replace-all"
					:label="deletes ? __('Delete in block') : __('Replace in block')"
					:tooltip="deletes ? __('Delete in block') : __('Replace in block')"
					@click.stop="replaceBlock(keys)" />
				<Button
					v-if="!readOnly"
					variant="ghost"
					size="xs"
					:icon="allExcluded ? 'lucide-plus' : 'lucide-x'"
					:label="allExcluded ? __('Include block') : __('Exclude block')"
					:tooltip="allExcluded ? __('Include block') : __('Exclude block')"
					@click.stop="toggleExcluded(keys)" />
			</div>
			<span
				v-else
				class="min-w-5 shrink-0 rounded-full bg-surface-gray-2 px-1.5 text-center text-xs text-ink-gray-6">
				{{ block.count }}
			</span>
		</div>
		<SearchMatchRow v-for="row in rows" :key="row.key" :row="row" />
	</div>
</template>
<script setup lang="ts">
import useCanvasStore from "@/stores/canvasStore";
import { __ } from "@/translation";
import { computed, onBeforeUnmount } from "vue";
import type { BlockGroup, MatchRow } from "./searchGroups";
import SearchMatchRow from "./SearchMatchRow.vue";
import { injectSearch } from "./useSearch";

const props = defineProps<{ block: BlockGroup; rows: MatchRow[] }>();

const canvasStore = useCanvasStore();
const {
	replaceOpen,
	deletes,
	hoveredKey,
	isExcluded,
	isCollapsed,
	isReplaceable,
	openBlock,
	toggleCollapsed,
	toggleExcluded,
	replaceBlock,
} = injectSearch();

const hovered = computed(() => hoveredKey.value === props.block.key);
const keys = computed(() => props.block.rows.map((row) => row.key));
const collapsed = computed(() => isCollapsed(props.block.key));
const allExcluded = computed(() => keys.value.every(isExcluded));
const readOnly = computed(() => props.block.matches.every((match) => match.field.readOnlyReason));
const replaceable = computed(() => props.block.rows.some(isReplaceable));

// only blocks on this canvas can be pointed at
function highlight(blockId: string | null) {
	if (props.block.source.isLive) canvasStore.activeCanvas?.setHoveredBlock(blockId);
}

// a replace can take the group away from under the pointer, and no mouseleave follows
onBeforeUnmount(() => {
	if (props.block.source.isLive && canvasStore.activeCanvas?.hoveredBlock === props.block.blockId)
		highlight(null);
});
</script>
