import { useDashboardState } from "@/composables/useDashboardState";
import useBuilderStore from "@/stores/builderStore";
import { __ } from "@/translation";
import { useDark, useToggle } from "@vueuse/core";
import { createResource, type DropdownOptions } from "frappe-ui";
import { computed, h } from "vue";

export function useDashboardAppMenu() {
	const builderStore = useBuilderStore();
	const { showTemplatesDialog, showSettingsDialog } = useDashboardState();
	const isDark = useDark({ attribute: "data-theme" });
	const toggleDark = useToggle(isDark);
	const apps = createResource({ url: "builder.api.get_apps", cache: "other_apps", auto: true });

	const appsSubmenu = computed(() =>
		(apps.data || []).map((app: { route: string; logo: string; title: string }) => ({
			label: app.title,
			icon: h("img", { src: app.logo }),
			onClick: () => window.open(app.route, "_self"),
		})),
	);

	return computed<DropdownOptions>(() => [
		{
			group: "Builder",
			hideLabel: true,
			// the editor does not open on a small screen, so a new page has nowhere to go
			options: builderStore.isSmallScreen
				? []
				: [{ label: __("New Page"), onClick: () => (showTemplatesDialog.value = true), icon: "lucide-plus" }],
		},
		{
			group: "Options",
			hideLabel: true,
			options: [
				{ label: __("Apps"), icon: "lucide-grid", submenu: appsSubmenu.value },
				{
					label: __("Toggle Theme"),
					onClick: () => toggleDark(),
					icon: isDark.value ? "lucide-sun" : "lucide-moon",
				},
				// a phone has a Settings tab, and shows this menu in it
				...(builderStore.isSmallScreen
					? []
					: [{ label: __("Settings"), onClick: () => (showSettingsDialog.value = true), icon: "lucide-settings" }]),
			],
		},
		{
			group: "Help",
			hideLabel: true,
			options: [
				{ label: __("Help"), onClick: () => window.open("https://t.me/frappebuilder"), icon: "lucide-info" },
			],
		},
	]);
}
