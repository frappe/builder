import { createRegistry, type RegistryItem } from "@/utils/createRegistry";
import { defineAsyncComponent, type Component } from "vue";
import { __ } from "@/translation";
import { isCloudBillingAvailable } from "@/composables/useCloudBilling";
import { fp, isHostEditor, isIsolated, isMounted } from "@/utils/frappePage";

export type SettingsGroup = "Current Page" | "Global";

export type SettingsItem = RegistryItem & {
	label: string;
	title: string;
	/** a lucide class name, or a component, such as a plugin's `lucideIcon()` */
	icon: string | Component;
	group: SettingsGroup;
	component: Component;
	disabled?: boolean;
	/** an async pane exposes its loader, so prefetch can warm it while the editor idles */
	load?: () => Promise<unknown>;
	/** false keeps a heavy pane out of the idle prefetch: it loads on first open */
	preload?: boolean;
	/** the pane brings its own title and padding, as the Cloud billing panel does */
	bare?: boolean;
};

/**
 * The app host's own editor edits its landing page and nothing else: the site's code, its users (every
 * member of the host), its routes, domains and billing are the host's, so their panes stay out of it.
 */
const offHostEditor = () => !isHostEditor;

/** a pane declares the loader once: register builds the component from it */
type SettingsPane = Omit<SettingsItem, "component"> & { load: () => Promise<{ default: Component }> };

// the sidebar renders groups in this order
export const settingsGroups: SettingsGroup[] = ["Current Page", "Global"];

/** raw group keys are compared throughout; these literals keep the headings extractable */
export const settingsGroupLabels: Record<SettingsGroup, string> = {
	"Current Page": __("Current Page"),
	Global: __("Global"),
};

export const settingsItems = createRegistry<SettingsItem>();

/**
 * Registered at module load, so every surface reads the same list however it
 * opens. The panes load on demand, so a surface that only reads the metadata,
 * as the command palette does, never pulls them into its chunk.
 *
 * A name doubles as the persisted settingsActiveTab value, so it must not change.
 */
const panes: SettingsPane[] = [
	{
		name: "page_general",
		label: __("General"),
		title: __("General"),
		icon: "lucide-settings",
		group: "Current Page",
		load: () => import("@/components/Settings/PageGeneral.vue"),
	},
	{
		name: "page_code",
		label: __("Code"),
		title: __("Page Code"),
		icon: "lucide-code",
		group: "Current Page",
		load: () => import("@/components/Settings/PageCode.vue"),
		condition: offHostEditor,
	},
	{
		name: "page_meta",
		label: __("Meta"),
		title: __("Meta"),
		icon: "lucide-square-dashed-bottom-code",
		group: "Current Page",
		load: () => import("@/components/Settings/PageMeta.vue"),
	},
	{
		name: "page_analytics",
		label: __("Analytics"),
		title: __("Page Analytics"),
		icon: "lucide-chart-bar",
		group: "Current Page",
		load: () => import("@/components/Settings/PageAnalytics.vue"),
		// the charting library behind both analytics panes is the largest chunk we ship
		preload: false,
	},
	{
		name: "global_general",
		label: __("General"),
		title: __("General"),
		icon: "lucide-settings",
		group: "Global",
		load: () => import("@/components/Settings/GlobalGeneral.vue"),
	},
	{
		name: "global_users",
		// a frappe.page site's members come from the app host, which mirrors them to this site
		label: isMounted ? __("Members") : __("Users"),
		title: isMounted ? __("Members") : __("Users"),
		icon: "lucide-users",
		group: "Global",
		load: () =>
			isMounted
				? import("@/components/Settings/FrappePageMembers.vue")
				: import("@/components/Settings/GlobalUsers.vue"),
		condition: offHostEditor,
	},
	{
		name: "global_code",
		label: __("Code"),
		title: __("Global Code"),
		icon: "lucide-code",
		group: "Global",
		load: () => import("@/components/Settings/GlobalCode.vue"),
		condition: offHostEditor,
	},
	{
		name: "global_redirects",
		label: __("Redirects"),
		title: __("Redirects"),
		icon: "lucide-shuffle",
		group: "Global",
		load: () => import("@/components/Settings/GlobalRedirects.vue"),
		condition: offHostEditor,
	},
	{
		name: "global_address",
		label: __("Address"),
		title: __("Site Address"),
		icon: "lucide-link",
		group: "Global",
		load: () => import("@/components/Settings/FrappePageAddress.vue"),
		condition: () => isMounted,
	},
	{
		name: "global_domains",
		label: __("Domains"),
		title: __("Custom Domains"),
		icon: "lucide-globe",
		group: "Global",
		// frappe.page adds and verifies domains on the app host's control site
		load: () =>
			isMounted
				? import("@/components/Settings/FrappePageDomains.vue")
				: import("@/components/Settings/GlobalDomains.vue"),
		// the boot data renders the Python bool, so "False" is a truthy string.
		// v2 sites show Cloud Settings' Domains panel below instead.
		condition: () =>
			offHostEditor() && (isMounted || (window.is_fc_site === "True" && !isCloudBillingAvailable.value)),
	},
	{
		name: "global_cloud_domains",
		label: __("Domains"),
		title: __("Custom Domains"),
		icon: "lucide-globe",
		group: "Global",
		load: () => import("@/components/Settings/GlobalCloudDomains.vue"),
		condition: () => offHostEditor() && !isMounted && isCloudBillingAvailable.value,
		bare: true,
	},
	{
		name: "global_billing",
		label: __("Billing"),
		title: __("Billing"),
		icon: "lucide-credit-card",
		group: "Global",
		load: () => import("@/components/Settings/GlobalBilling.vue"),
		condition: () => offHostEditor() && isCloudBillingAvailable.value,
		bare: true,
	},
	{
		name: "global_analytics",
		label: __("Analytics"),
		title: __("Site Analytics"),
		icon: "lucide-chart-bar",
		group: "Global",
		load: () => import("@/components/Settings/GlobalAnalytics.vue"),
		preload: false,
	},
	{
		name: "global_developer",
		label: __("Developer"),
		title: __("Developer Settings"),
		icon: "lucide-terminal",
		group: "Global",
		load: () => import("@/components/Settings/GlobalDeveloper.vue"),
		// an isolated canvas runs no Block Client Scripts, so both of its settings are moot there
		condition: () => !isIsolated,
	},
	{
		name: "global_agents",
		label: __("AI Agents"),
		title: __("Connect Your Agent"),
		icon: "lucide-bot",
		group: "Global",
		load: () =>
			isMounted
				? import("@/components/Settings/FrappePageAgents.vue")
				: import("@/components/Settings/GlobalAgents.vue"),
		// elsewhere the agent signs in at the site's own address; an isolated site's live address serves no
		// sign-in or API, so there it needs the app host's MCP server
		condition: () => !isIsolated || Boolean(fp.mcp_url),
	},
	{
		name: "global_plugins",
		label: __("Plugins"),
		title: __("Plugins"),
		icon: "lucide-plug",
		group: "Global",
		load: () => import("@/components/Settings/GlobalPlugins.vue"),
	},
];

panes.forEach((pane) => settingsItems.register({ ...pane, component: defineAsyncComponent(pane.load) }));

// warmed on idle by prefetchBuilderSettings, so the first open never waits on a chunk
export const preloadSettingsPanes = () =>
	settingsItems.visible.value.filter((item) => item.preload !== false).forEach((item) => item.load?.());
