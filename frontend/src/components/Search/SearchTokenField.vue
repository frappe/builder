<template>
	<!-- stands in for a text input once a token is picked, and takes the same keys -->
	<div
		ref="field"
		tabindex="0"
		class="flex h-7 items-center rounded-4 border border-[--surface-gray-2] bg-surface-gray-2 px-1 outline-none focus:border-outline-gray-4 focus:bg-surface-base"
		@keydown="onKeydown">
		<TokenPill :token="token" clearable @clear="emit('clear')" />
	</div>
</template>
<script setup lang="ts">
import { ref } from "vue";
import TokenPill from "./TokenPill.vue";

defineProps<{ token: string }>();
const emit = defineEmits<{ clear: []; keydown: [event: KeyboardEvent] }>();

const field = ref<HTMLElement | null>(null);

function onKeydown(event: KeyboardEvent) {
	if (event.key === "Backspace") emit("clear");
	else emit("keydown", event);
}

defineExpose({ focus: () => field.value?.focus() });
</script>
