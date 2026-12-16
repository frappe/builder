<template>
	<BottomSheet v-model:open="open">
		<SheetHeader :title="pane?.label ?? __('Settings')">
			<template v-if="pane" #prefix>
				<Button
					variant="ghost"
					icon="lucide-chevron-left"
					:aria-label="__('Back')"
					@click="paneName = null" />
			</template>
		</SheetHeader>
		<div class="h-[75dvh] overflow-y-auto">
			<SettingsMenu :groups="groups" :pane="pane" @open="paneName = $event" />
		</div>
	</BottomSheet>
</template>
<script setup lang="ts">
import SheetHeader from "@/components/SheetHeader.vue";
import { settingsGroupLabels, settingsGroups, settingsItems } from "@/components/Settings";
import SettingsMenu from "@/components/Settings/SettingsMenu.vue";
import { __ } from "@/translation";
import { BottomSheet, Button } from "frappe-ui";
import { computed, ref, watch } from "vue";

const open = defineModel<boolean>("open", { default: false });
const paneName = ref<string | null>(null);

const groups = computed(() =>
	settingsGroups
		.map((group) => ({
			title: settingsGroupLabels[group],
			items: settingsItems.visible.value.filter((item) => item.group === group && !item.disabled),
		}))
		.filter((group) => group.items.length),
);
const pane = computed(() =>
	groups.value.flatMap((group) => group.items).find((item) => item.name === paneName.value),
);

watch(open, (isOpen) => !isOpen && (paneName.value = null));
</script>
