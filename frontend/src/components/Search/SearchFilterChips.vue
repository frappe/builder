<template>
	<div v-if="chips.length" class="flex flex-wrap items-center gap-1">
		<Button
			v-for="chip in chips"
			:key="chip.key"
			class="max-w-full"
			size="xs"
			iconRight="lucide-x"
			:label="chip.label"
			:tooltip="chip.tooltip || __('Remove filter')"
			@click="chip.remove" />
		<Button size="xs" variant="ghost" :label="__('Clear')" @click="clear" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { computed } from "vue";
import { kindOptions } from "./searchKinds";
import { injectSearch } from "./useSearch";

const { filter } = injectSearch();

interface Chip {
	key: string;
	label: string;
	tooltip?: string;
	remove: () => void;
}

const chips = computed(() => {
	const chips: Chip[] = kindOptions()
		.filter((kind) => filter.kinds.includes(kind.value))
		.map((kind) => ({
			key: kind.value,
			label: kind.label,
			remove: () => filter.kinds.splice(filter.kinds.indexOf(kind.value), 1),
		}));
	if (filter.property) {
		const remove = () => (filter.property = "");
		chips.push({ key: "property", label: __("Property: {0}", [filter.property]), remove });
	}
	if (filter.properties.length) {
		const remove = () => (filter.properties = []);
		const [first] = filter.properties;
		const label =
			filter.properties.length === 1
				? __("Property: {0}", [first])
				: __("{0} properties", [filter.properties.length]);
		chips.push({ key: "properties", label, tooltip: filter.properties.join(", "), remove });
	}
	return chips;
});

function clear() {
	filter.kinds = [];
	filter.property = "";
	filter.properties = [];
}
</script>
