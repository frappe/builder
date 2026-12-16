<template>
	<MobileNav>
		<MobileNavItem :label="__('Pages')" :route="{ name: 'home' }" :active="route.name === 'home'">
			<template #default="{ active }">
				<FilesIcon class="size-6" :class="active ? 'text-ink-gray-8' : 'text-ink-gray-5'" />
			</template>
		</MobileNavItem>
		<!-- one tab for dashboards: it opens the last one, and its title switches between them -->
		<MobileNavItem
			v-if="items.length"
			:label="items.length === 1 ? items[0].label : __('Dashboards')"
			:icon="items.length === 1 ? items[0].icon : 'lucide-layout-dashboard'"
			:route="{ name: 'dashboard-item', params: { item: openItem } }"
			:active="Boolean(route.params.item)" />
		<MobileNavItem
			:label="__('Settings')"
			:route="{ name: 'settings' }"
			:active="Boolean(route.meta.settings)">
			<template #default="{ active }">
				<SettingsIcon class="size-6" :class="active ? 'text-ink-gray-8' : 'text-ink-gray-5'" />
			</template>
		</MobileNavItem>
	</MobileNav>
</template>
<script setup lang="ts">
import { dashboardItems } from "@/components/DashboardItems";
import FilesIcon from "@/components/Icons/Files.vue";
import SettingsIcon from "@/components/Icons/SettingsGear.vue";
import { __ } from "@/translation";
import { MobileNav, MobileNavItem } from "frappe-ui";
import { useStorage } from "@vueuse/core";
import { computed, watch } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const items = dashboardItems.visible;
// kept across reloads; a plugin turned off since then falls back to the first dashboard
const lastItem = useStorage("lastDashboardItem", "");
const openItem = computed(() =>
	items.value.some((item) => item.name === lastItem.value) ? lastItem.value : items.value[0].name,
);
watch(
	() => route.params.item,
	(item) => item && (lastItem.value = String(item)),
	{ immediate: true },
);
</script>
