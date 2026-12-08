<template>
	<div class="flex flex-col pb-3">
		<Button
			v-if="limited.hiddenBefore"
			class="mx-3 mt-2"
			:label="__('Show {0} earlier', [Math.min(PAGE_SIZE, limited.hiddenBefore)])"
			@click="showEarlier" />
		<template v-for="group in limited.visible" :key="group.source.document.id">
			<SearchSourceHeader v-if="scope === 'all'" :group="group" />
			<div class="px-2" :class="{ 'pt-1': scope !== 'all' }">
				<SearchResultBlock
					v-for="visible in group.blocks"
					:key="visible.block.key"
					:block="visible.block"
					:rows="visible.rows" />
			</div>
		</template>
		<Button
			v-if="limited.hiddenAfter"
			class="mx-3 mt-2"
			:label="__('Show {0} more', [Math.min(PAGE_SIZE, limited.hiddenAfter)])"
			@click="showMore" />
		<SearchEmpty v-if="!matchCount && !searchingPages" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import SearchEmpty from "./SearchEmpty.vue";
import SearchResultBlock from "./SearchResultBlock.vue";
import SearchSourceHeader from "./SearchSourceHeader.vue";
import { injectSearch, PAGE_SIZE } from "./useSearch";

const { scope, matchCount, searchingPages, limited, showMore, showEarlier } = injectSearch();
</script>
