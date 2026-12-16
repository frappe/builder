<template>
	<DashboardMobileHeader
		v-if="builderStore.isSmallScreen"
		:title="crumbs.at(-1)?.label"
		:menu="backPath ? undefined : dashboardMenu"
		:menu-title="__('Dashboards')">
		<template v-if="backPath" #prefix>
			<Button
				variant="ghost"
				icon="lucide-chevron-left"
				:aria-label="__('Back')"
				@click="navigate(backPath)" />
		</template>
		<template v-if="actions.length || primaryButton" #suffix>
			<AdaptiveDropdown v-if="actions.length" :title="crumbs.at(-1)?.label" :options="sheetOptions">
				<Button icon="lucide-ellipsis" :aria-label="__('More')" />
			</AdaptiveDropdown>
			<Button v-if="primaryButton" v-bind="primaryButton" />
		</template>
	</DashboardMobileHeader>
	<div
		v-else
		class="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-outline-gray-1 bg-surface-base px-3 py-1">
		<Breadcrumbs :items="breadcrumbs" />
		<div class="flex shrink-0 items-center gap-2">
			<template v-for="action in actions" :key="action.label">
				<Dropdown v-if="action.options" :options="action.options" align="end">
					<Button v-bind="buttonContent(action)" :disabled="action.disabled" />
				</Dropdown>
				<Button
					v-else
					v-bind="buttonContent(action)"
					variant="ghost"
					:loading="action.loading"
					:disabled="action.disabled"
					@click="action.onClick?.()" />
			</template>
			<Button v-if="primaryButton" v-bind="primaryButton" />
		</div>
	</div>
</template>
<script setup lang="ts">
import AdaptiveDropdown from "@/components/Controls/AdaptiveDropdown.vue";
import {
	currentDashboardItemHeader,
	dashboardItems,
	type DashboardItemAction,
	type DashboardItemProps,
} from "@/components/DashboardItems";
import DashboardMobileHeader from "@/components/DashboardMobile/DashboardMobileHeader.vue";
import useBuilderStore from "@/stores/builderStore";
import { __ } from "@/translation";
import { Breadcrumbs, Button, Dropdown, type DropdownOptions } from "frappe-ui";
import { computed } from "vue";
import { useRouter } from "vue-router";

// the item, not the plugin, owns the header, so a plugin only describes it
const props = defineProps<{ item: string; label: string; navigate: DashboardItemProps["navigate"] }>();

const builderStore = useBuilderStore();
const router = useRouter();

const header = computed(currentDashboardItemHeader);
const actions = computed(() => header.value.actions ?? []);
const primaryButton = computed(() => {
	const action = header.value.primaryAction;
	if (!action) return null;
	const { label, icon, loading, disabled, onClick } = action;
	return { variant: "solid" as const, label, iconLeft: icon, loading, disabled, onClick: () => onClick?.() };
});
const crumbs = computed(() => header.value.crumbs ?? [{ label: props.label }]);
// the top of a dashboard switches to the others
const dashboardMenu = computed(() =>
	dashboardItems.visible.value.length > 1
		? dashboardItems.visible.value.map(({ name, label, icon }) => ({
				label,
				icon,
				selected: name === props.item,
				onClick: () => router.push({ name: "dashboard-item", params: { item: name } }),
			}))
		: undefined,
);
const backPath = computed(() => [...crumbs.value.slice(0, -1)].reverse().find((crumb) => crumb.path)?.path);
const breadcrumbs = computed(() =>
	crumbs.value.map(({ label, path }) =>
		path
			? {
					label,
					href: router.resolve({ name: "dashboard-item", params: { item: props.item, path } }).href,
					onClick: () => props.navigate(path),
				}
			: { label },
	),
);

// an action with an icon is an icon button; a menu without one shows its label and a chevron
const buttonContent = (action: DashboardItemAction) =>
	action.icon
		? { icon: action.icon, tooltip: action.label, "aria-label": action.label }
		: { label: action.label, iconRight: action.options ? "lucide-chevrons-up-down" : undefined };

// a phone shows one sheet: each menu's items, then the buttons, with no headings
const sheetOptions = computed(() => {
	const menus = actions.value
		.filter((action) => action.options)
		.map((action) => action.options!.flatMap((option) => ("group" in option ? option.options : [option])));
	const buttons = actions.value
		.filter((action) => !action.options)
		.map(({ label, icon, disabled, onClick }) => ({ label, icon, disabled, onClick: () => onClick?.() }));
	return [...menus, ...(buttons.length ? [buttons] : [])].map((options) => ({
		group: "",
		hideLabel: true,
		options,
	})) as DropdownOptions;
});
</script>
