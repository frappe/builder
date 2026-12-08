<template>
	<div class="flex flex-col items-center gap-3 px-3 py-8 text-center">
		<p class="text-sm text-ink-gray-5">{{ message }}</p>
		<Button v-if="scope === 'selection'" :label="__('Search this page')" @click="setScope('page')" />
		<Button v-else-if="scope !== 'all'" :label="__('Search all pages')" @click="setScope('all')" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { computed } from "vue";
import { injectSearch } from "./useSearch";

const { scope, live, setScope } = injectSearch();

const message = computed(() => {
	if (scope.value === "selection") return __("No matches in the selection");
	if (scope.value === "all") return __("No matches on any page");
	return live.isFragment() ? __("No matches in this component") : __("No matches on this page");
});
</script>
