<template>
	<PageHeader>
		<div class="flex min-w-0 items-center gap-1">
			<!-- a nested view puts its back button here -->
			<slot name="prefix" />
			<!-- the title switches between the places of its area: folders, settings or dashboards -->
			<AdaptiveDropdown v-if="menu?.length" :options="menu" :title="menuTitle">
				<button
					type="button"
					class="flex h-8 min-w-0 items-center gap-1 rounded-4 px-1 active:bg-surface-gray-2">
					<span class="text-xl-semibold truncate text-ink-gray-9">{{ title }}</span>
					<span class="lucide-chevron-down size-4 shrink-0 text-ink-gray-5" aria-hidden="true" />
				</button>
			</AdaptiveDropdown>
			<span v-else class="text-xl-semibold truncate px-1 text-ink-gray-9">{{ title }}</span>
		</div>
		<div v-if="$slots.suffix" class="flex shrink-0 items-center gap-2">
			<slot name="suffix" />
		</div>
	</PageHeader>
</template>
<script setup lang="ts">
import AdaptiveDropdown from "@/components/Controls/AdaptiveDropdown.vue";
import { PageHeader, type DropdownOptions } from "frappe-ui";

defineProps<{ title?: string; menu?: DropdownOptions; menuTitle?: string }>();
</script>
