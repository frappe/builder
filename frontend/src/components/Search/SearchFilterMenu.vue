<template>
	<Popover>
		<template #trigger>
			<Button
				variant="ghost"
				icon="lucide-list-filter"
				:label="__('Filter')"
				:tooltip="__('Filter')"
				:class="{ '!bg-surface-gray-3 !text-ink-gray-9': active }" />
		</template>
		<template #default>
			<div class="w-52 p-1">
				<div class="px-2 py-1.5 text-xs text-ink-gray-5">{{ __("Search in") }}</div>
				<label
					v-for="kind in kinds"
					:key="kind.value"
					class="flex cursor-pointer items-center gap-2 rounded-4 px-2 py-1.5 text-sm text-ink-gray-8 hover:bg-surface-gray-2">
					<Checkbox
						:modelValue="filter.kinds.includes(kind.value)"
						@update:modelValue="toggleKind(kind.value)" />
					{{ kind.label }}
				</label>
				<div class="mt-1 border-t border-outline-gray-1 px-1 pb-1 pt-2">
					<BuilderInput
						type="text"
						:placeholder="__('Style property, e.g. padding')"
						:modelValue="filter.property"
						@input="(value: string) => (filter.property = value)" />
				</div>
			</div>
		</template>
	</Popover>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import type { FieldKind } from "@/utils/search";
import { Checkbox, Popover } from "frappe-ui";
import { computed } from "vue";
import { kindOptions } from "./searchKinds";
import { injectSearch } from "./useSearch";

const { filter } = injectSearch();
const kinds = kindOptions();

const active = computed(() => Boolean(filter.kinds.length || filter.property || filter.properties.length));

function toggleKind(kind: FieldKind) {
	const index = filter.kinds.indexOf(kind);
	if (index === -1) filter.kinds.push(kind);
	else filter.kinds.splice(index, 1);
}
</script>
