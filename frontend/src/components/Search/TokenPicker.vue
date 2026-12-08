<template>
	<!-- the combobox anchors to its trigger's element, so the tooltip goes on a wrapper, not the button -->
	<Tooltip :text="label">
		<span class="inline-flex shrink-0">
			<Combobox
				:modelValue="modelValue"
				:options="options"
				:placeholder="__('Search tokens')"
				:empty-text="__('No tokens')"
				@update:modelValue="(name) => name && emit('pick', String(name))">
				<template #trigger>
					<Button
						variant="ghost"
						icon="lucide-aperture"
						:aria-label="label"
						:class="{ '!bg-surface-gray-3 !text-ink-gray-9 ring-1 ring-outline-gray-3': highlight }" />
				</template>
				<template #item-prefix="{ item }">
					<TokenSwatch :token="String(item.value)" />
				</template>
			</Combobox>
		</span>
	</Tooltip>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { Combobox, Tooltip } from "frappe-ui";
import { computed } from "vue";
import TokenSwatch from "./TokenSwatch.vue";
import { useSearchTokens } from "./useSearchTokens";

defineProps<{ modelValue?: string | null; label: string; highlight?: boolean }>();
const emit = defineEmits<{ pick: [name: string] }>();

const tokens = useSearchTokens();

// groups in alphabetical order, tokens without a group last
const options = computed(() => {
	const groups = new Map<string, { label: string; value: string }[]>();
	for (const token of tokens.tokens.value) {
		const group = token.group || "";
		if (!groups.has(group)) groups.set(group, []);
		groups.get(group)!.push({ label: token.token_name, value: token.name });
	}
	return [...groups]
		.sort(([a], [b]) => (!a ? 1 : !b ? -1 : a.localeCompare(b)))
		.map(([group, options]) => ({ group: group || __("Ungrouped"), options }));
});
</script>
