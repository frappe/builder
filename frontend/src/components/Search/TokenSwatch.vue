<template>
	<span
		v-if="color"
		class="size-3 shrink-0 rounded-full border border-outline-gray-2"
		:style="{ background: color }"
		aria-hidden="true" />
	<span
		v-else-if="missing"
		class="lucide-triangle-alert size-3 shrink-0 text-ink-amber-6"
		aria-hidden="true" />
	<span v-else-if="type === 'Font'" class="lucide-type size-3 shrink-0 text-ink-gray-5" aria-hidden="true" />
	<span v-else class="lucide-ruler size-3 shrink-0 text-ink-gray-5" aria-hidden="true" />
</template>
<script setup lang="ts">
import { tokenType } from "@/utils/useBuilderToken";
import { computed } from "vue";
import { useSearchTokens } from "./useSearchTokens";

// a token's colour, or a glyph for its type; `swatch` shows a raw colour instead
const props = defineProps<{ token?: string; swatch?: string }>();

const tokens = useSearchTokens();
const builderToken = computed(() => (props.token ? tokens.find(props.token) : undefined));
const color = computed(() => props.swatch || (props.token ? tokens.swatch(props.token) : undefined));
const missing = computed(() => Boolean(props.token) && !builderToken.value);
const type = computed(() => (builderToken.value ? tokenType(builderToken.value) : undefined));
</script>
