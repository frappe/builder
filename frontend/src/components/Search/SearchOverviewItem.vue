<template>
	<button
		type="button"
		class="flex h-7 w-full items-center gap-2 rounded-4 px-1.5 text-left text-sm hover:bg-surface-gray-2"
		@click="emit('pick')">
		<span class="grid size-4 shrink-0 place-items-center" aria-hidden="true">
			<TokenSwatch v-if="section === 'tokens'" :token="item.value" />
			<TokenSwatch v-else-if="section === 'colors'" :swatch="item.swatch" />
			<span
				v-else-if="section === 'fonts'"
				class="text-sm text-ink-gray-7"
				:style="{ fontFamily: item.value }">
				Aa
			</span>
			<span v-else :class="[SECTION_ICONS[section], 'size-3.5 text-ink-gray-5']" />
		</span>
		<span
			class="min-w-0 flex-1 truncate"
			:class="item.missing ? 'text-ink-amber-7' : 'text-ink-gray-8'"
			:style="section === 'fonts' ? { fontFamily: item.value } : undefined"
			:title="item.value">
			{{ section === "tokens" && !item.missing ? tokens.label(item.value) : item.display }}
		</span>
		<span v-if="item.property" class="max-w-[40%] shrink-0 truncate text-xs text-ink-gray-4">
			{{ item.property }}
		</span>
		<span class="shrink-0 text-xs tabular-nums text-ink-gray-5">{{ item.count }}</span>
	</button>
</template>
<script setup lang="ts">
import type { OverviewItem, OverviewSectionId } from "@/utils/search";
import TokenSwatch from "./TokenSwatch.vue";
import { useSearchTokens } from "./useSearchTokens";

defineProps<{ item: OverviewItem; section: OverviewSectionId }>();
const emit = defineEmits<{ pick: [] }>();

const tokens = useSearchTokens();

const SECTION_ICONS: Partial<Record<OverviewSectionId, string>> = {
	fontSizes: "lucide-type",
	spacing: "lucide-space",
	radius: "lucide-square-round-corner",
	links: "lucide-link",
	images: "lucide-image",
	classes: "lucide-hash",
	tags: "lucide-code-xml",
	dataKeys: "lucide-database",
};
</script>
