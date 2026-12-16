<template>
	<!-- the settings dialog's list and pane, one after the other on a phone -->
	<div v-if="!settingsLoaded" class="p-4 text-p-base text-ink-gray-5">{{ __("Loading...") }}</div>
	<div v-else-if="pane" :class="{ 'px-4 pb-10': !pane.bare }">
		<component :is="pane.component" />
	</div>
	<div v-else role="list" class="flex flex-col px-2 pb-2">
		<template v-for="group in groups" :key="group.title">
			<div v-if="group.title" class="px-3 pb-1 pt-2 text-p-sm text-ink-gray-5">{{ group.title }}</div>
			<ItemListRow
				v-for="item in group.items"
				:key="item.name"
				size="lg"
				class="cursor-pointer"
				role="listitem"
				tabindex="0"
				@click="emit('open', item.name)"
				@keydown.enter="emit('open', item.name)">
				<template #prefix>
					<Icon :icon="item.icon" class="size-4 text-ink-gray-6" />
				</template>
				{{ item.label }}
				<template #suffix>
					<span class="lucide-chevron-right size-4 text-ink-gray-5" aria-hidden="true" />
				</template>
			</ItemListRow>
		</template>
		<slot />
	</div>
</template>
<script setup lang="ts">
import type { SettingsItem } from "@/components/Settings";
import { loadSettings } from "@/data/builderSettings";
import { __ } from "@/translation";
import { Icon, ItemListRow } from "frappe-ui";
import { onMounted, ref } from "vue";

defineProps<{ groups: { title?: string; items: SettingsItem[] }[]; pane?: SettingsItem }>();
const emit = defineEmits<{ open: [name: string] }>();
const settingsLoaded = ref(false);

onMounted(async () => {
	await loadSettings();
	settingsLoaded.value = true;
});
</script>
