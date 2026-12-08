<template>
	<Tooltip :text="label">
		<button
			type="button"
			class="grid size-5 shrink-0 place-items-center rounded-3 text-ink-gray-5 transition-colors hover:bg-surface-gray-3 hover:text-ink-gray-8"
			:class="{ '!bg-surface-gray-4 !text-ink-gray-9': modelValue }"
			:aria-label="label"
			:aria-pressed="modelValue"
			@mousedown.prevent
			@click="modelValue = !modelValue">
			<span :class="[icon, 'size-3.5']" aria-hidden="true" />
		</button>
	</Tooltip>
</template>
<script setup lang="ts">
import { Tooltip } from "frappe-ui";

defineProps<{ icon: string; label: string }>();

const modelValue = defineModel<boolean>({ default: false });
</script>
