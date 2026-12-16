<template>
	<DashboardMobileHeader :title="pane?.label ?? __('Settings')">
		<template v-if="pane" #prefix>
			<Button
				variant="ghost"
				icon="lucide-chevron-left"
				:aria-label="__('Back')"
				@click="router.push({ name: 'settings' })" />
		</template>
	</DashboardMobileHeader>
	<SettingsMenu class="pt-2" :groups="[{ items: globalItems }]" :pane="pane" @open="openPane">
		<div class="mx-3 my-1 border-t border-outline-gray-1" />
		<!-- the Builder menu: a phone has no sidebar to hold it -->
		<template v-for="option in appOptions" :key="option.label">
			<AdaptiveDropdown v-if="option.submenu" :options="option.submenu" :title="option.label">
				<ItemListRow size="lg" class="cursor-pointer" role="listitem" tabindex="0">
					<template #prefix><Icon :icon="option.icon" class="size-4 text-ink-gray-6" /></template>
					{{ option.label }}
					<template #suffix>
						<span class="lucide-chevron-right size-4 text-ink-gray-5" aria-hidden="true" />
					</template>
				</ItemListRow>
			</AdaptiveDropdown>
			<ItemListRow
				v-else
				size="lg"
				class="cursor-pointer"
				role="listitem"
				tabindex="0"
				@click="option.onClick?.()"
				@keydown.enter="option.onClick?.()">
				<template #prefix><Icon :icon="option.icon" class="size-4 text-ink-gray-6" /></template>
				{{ option.label }}
			</ItemListRow>
		</template>
	</SettingsMenu>
</template>
<script setup lang="ts">
import AdaptiveDropdown from "@/components/Controls/AdaptiveDropdown.vue";
import DashboardMobileHeader from "@/components/DashboardMobile/DashboardMobileHeader.vue";
import { settingsItems } from "@/components/Settings";
import SettingsMenu from "@/components/Settings/SettingsMenu.vue";
import { useDashboardAppMenu } from "@/composables/useDashboardAppMenu";
import { __ } from "@/translation";
import { Button, Icon, ItemListRow } from "frappe-ui";
import { computed } from "vue";
import { useRouter } from "vue-router";

const props = defineProps<{ paneName?: string }>();

const router = useRouter();
// the dashboard has no current page, so only the global panes apply, as in the settings dialog's onlyGlobal mode
const globalItems = computed(() =>
	settingsItems.visible.value.filter((item) => item.group === "Global" && !item.disabled),
);
const pane = computed(() => globalItems.value.find((item) => item.name === props.paneName));
const openPane = (name: string) => router.push({ name: "settings-pane", params: { pane: name } });
const appMenu = useDashboardAppMenu();
const appOptions = computed(() =>
	appMenu.value.flatMap((group) => ("group" in group ? group.options : [group])),
);
</script>
