import { createRegistry, type RegistryItem } from "@/utils/createRegistry";
import type { DropdownOptions } from "frappe-ui";
import { onUnmounted, shallowRef, type Component } from "vue";

/**
 * A view of the dashboard, beside All Pages. It opens at /dashboard/<name> and fills the area right of the sidebar.
 * Its component gets `DashboardItemProps`, so the URL after /dashboard/<name>/ can keep where the user is.
 */
export type DashboardItem = RegistryItem & {
	label: string;
	/** a lucide class name, or a component, such as a plugin's `lucideIcon()` */
	icon: string | Component;
	component: Component;
	props?: () => Record<string, unknown>;
};

export type DashboardItemProps = {
	/** the URL segments after /dashboard/<name>/ */
	path: string[];
	/** goes to /dashboard/<name>/<path>. Replace keeps the browser history as it is */
	navigate: (path: string[], options?: { replace?: boolean }) => void;
};

export const dashboardItems = createRegistry<DashboardItem>();

export type DashboardItemCrumb = { label: string; path?: string[] };

/** a button, or a menu when it has options */
export type DashboardItemAction = {
	label: string;
	icon?: string | Component;
	onClick?: () => void;
	options?: DropdownOptions;
	loading?: boolean;
	disabled?: boolean;
};

/** What a dashboard item's header shows. Builder draws it, so every view's header looks the same. */
export type DashboardItemHeader = {
	/** a crumb with a path links to it. The last crumb is the open view. Defaults to the item's label */
	crumbs?: DashboardItemCrumb[];
	actions?: DashboardItemAction[];
	/** the main button, last and solid. It stays in the header on a phone */
	primaryAction?: Omit<DashboardItemAction, "options">;
};

const headerGetter = shallowRef<(() => DashboardItemHeader) | null>(null);
export const currentDashboardItemHeader = () => headerGetter.value?.() ?? {};

/** Call in the setup of a dashboard item's view. The header follows the getter until the view unmounts. */
export function setDashboardItemHeader(getter: () => DashboardItemHeader) {
	headerGetter.value = getter;
	// the next view sets its header before this one unmounts
	onUnmounted(() => {
		if (headerGetter.value === getter) headerGetter.value = null;
	});
}
