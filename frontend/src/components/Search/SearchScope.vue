<template>
	<div class="flex items-center gap-1">
		<TabButtons
			class="min-w-0 flex-1"
			fluid
			:modelValue="scope"
			:options="options"
			@update:modelValue="pick" />
		<SearchFilterMenu />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { TabButtons } from "frappe-ui";
import { computed } from "vue";
import SearchFilterMenu from "./SearchFilterMenu.vue";
import { injectSearch, type SearchScope } from "./useSearch";

const { scope, hasSelection, live, setScope } = injectSearch();

const options = computed(() => [
	{
		label: __("Selection"),
		value: "selection",
		disabled: !hasSelection.value && scope.value !== "selection",
	},
	{ label: live.isFragment() ? __("Component") : __("Page"), value: "page" },
	{ label: __("All pages"), value: "all" },
]);

const pick = (value: unknown) => setScope(value as SearchScope);
</script>
