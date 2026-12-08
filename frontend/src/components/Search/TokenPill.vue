<template>
	<span
		class="inline-flex h-5 min-w-0 max-w-full items-center gap-1 rounded-3 bg-surface-gray-3 pl-1.5 text-sm text-ink-gray-8"
		:class="clearable ? 'pr-0.5' : 'pr-1.5'">
		<TokenSwatch :token="token" />
		<span class="truncate">{{ tokens.label(token) }}</span>
		<button
			v-if="clearable"
			type="button"
			class="grid size-4 shrink-0 place-items-center rounded-2 text-ink-gray-5 hover:bg-surface-gray-4 hover:text-ink-gray-8"
			:aria-label="__('Back to text')"
			@click.stop="emit('clear')">
			<span class="lucide-x size-3" aria-hidden="true" />
		</button>
	</span>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import TokenSwatch from "./TokenSwatch.vue";
import { useSearchTokens } from "./useSearchTokens";

withDefaults(defineProps<{ token: string; clearable?: boolean }>(), { clearable: false });
const emit = defineEmits<{ clear: [] }>();

const tokens = useSearchTokens();
</script>
