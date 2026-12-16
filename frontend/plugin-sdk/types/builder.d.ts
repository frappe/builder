/**
 * The types of "builder", the editor's own module that a plugin imports.
 *
 * The editor serves the module itself, so these declarations are the only part
 * that a plugin's build reads. Keep them the same as
 * `frontend/src/host/builder.ts` in Builder.
 *
 * The registries and the plugin context are typed in full. The stores,
 * `Block` and `blockController` are typed loosely for now, because their real
 * types reach most of the editor's source.
 */
declare module "builder" {
	import type { Component, ComputedRef, DefineComponent, SlotsType } from "vue";

	type RegistryEntry = {
		name: string;
		/** The item shows before the item of this name. */
		before?: string;
		/** The item shows after the item of this name. */
		after?: string;
	};

	type RegistryItem = RegistryEntry & { condition?: () => boolean };

	export type Registry<T> = {
		/** Answers with its own unregister. A second item with the same name replaces the first. */
		register: (item: T) => () => void;
		unregister: (name: string) => boolean;
		all: ComputedRef<T[]>;
		visible: ComputedRef<T[]>;
	};

	export type LeftPanelTab = RegistryItem & {
		label: string;
		/** A lucide class name that Builder already uses, or a component such as `lucideIcon("lucide-blocks")`. */
		icon: string | Component;
		/** Selecting a block keeps this tab open. Without it, the editor shows the layers. */
		keepOpenOnSelection?: boolean;
		component?: Component;
		props?: () => Record<string, unknown>;
		shortcut?: string;
		minWidth?: number;
		lazy?: boolean;
		preload?: () => boolean;
		action?: () => void;
		isActive?: () => boolean;
	};

	export type ToolbarItem = RegistryItem & {
		region: "left" | "center" | "right";
		component: Component;
		props?: () => Record<string, unknown>;
	};

	export type BlockMenuContext = { block: Block; target: HTMLElement; fromLayersPanel: boolean };

	export type ContextMenuOption = RegistryEntry & {
		label: string;
		action: (context: BlockMenuContext) => void;
		condition?: (context: BlockMenuContext) => boolean;
		disabled?: (context: BlockMenuContext) => boolean;
	};

	export type BlockProperty = {
		component: Component;
		getProps?: () => Record<string, unknown>;
		events?: Record<string, unknown>;
		searchKeyWords: string;
		condition?: () => boolean;
		innerText?: string;
		usedStyleProperties?: string[];
	};

	export type PropertySection = RegistryItem & {
		properties: BlockProperty[] | (() => BlockProperty[]);
		collapsed?: boolean | ComputedRef<boolean>;
	};

	export type SettingsItem = RegistryItem & {
		label: string;
		title: string;
		icon: string | Component;
		group: "Current Page" | "Global";
		component: Component;
		disabled?: boolean;
	};

	/** A block template in the Block Templates panel. Click inserts the block, and drag drops it on the canvas. */
	export type PluginBlockTemplate = RegistryItem & {
		label: string;
		/** A category the panel has, or a new one, which shows after Builder's own. */
		category: string;
		/** An image URL, shown as the card's preview. */
		preview?: string;
		/** Shown when there is no preview. */
		icon?: string | Component;
		/** Called on each insert. It must be synchronous, because a drag sets its data in dragstart. */
		getBlock: () => Record<string, unknown>;
	};

	/**
	 * A view of the dashboard, beside All Pages. It opens at /dashboard/<name> and fills the area right of the sidebar.
	 * Its component gets `DashboardItemProps`, so the URL after /dashboard/<name>/ can keep where the user is.
	 */
	export type DashboardItem = RegistryItem & {
		label: string;
		icon: string | Component;
		component: Component;
		props?: () => Record<string, unknown>;
	};

	export const leftPanelTabs: Registry<LeftPanelTab>;
	export const toolbarItems: Registry<ToolbarItem>;
	export const blockContextMenuOptions: Registry<ContextMenuOption>;
	export const propertySections: Registry<PropertySection>;
	export const settingsItems: Registry<SettingsItem>;
	export const blockTemplates: Registry<PluginBlockTemplate>;
	export type DashboardItemProps = {
		/** The URL segments after /dashboard/<name>/. */
		path: string[];
		/** Goes to /dashboard/<name>/<path>. Replace keeps the browser history as it is. */
		navigate: (path: string[], options?: { replace?: boolean }) => void;
	};

	export const dashboardItems: Registry<DashboardItem>;

	export type DashboardItemCrumb = { label: string; path?: string[] };

	/** A button, or a menu when it has options. */
	export type DashboardItemAction = {
		label: string;
		/** a lucide class name, or a component, such as `lucideIcon()` */
		icon?: string | Component;
		onClick?: () => void;
		options?: unknown[];
		loading?: boolean;
		disabled?: boolean;
	};

	/**
	 * What a dashboard item's header shows. Builder draws the header of every dashboard item, so all of
	 * them look the same: breadcrumbs and buttons on desktop, Builder's phone header on a phone, where the
	 * actions share one sheet.
	 */
	export type DashboardItemHeader = {
		/** A crumb with a path links to it. The last crumb is the open view. Defaults to the item's label. */
		crumbs?: DashboardItemCrumb[];
		actions?: DashboardItemAction[];
		/** The main button, last and solid. It stays in the header on a phone. */
		primaryAction?: Omit<DashboardItemAction, "options">;
	};

	/** Call in the setup of a dashboard item's view. The header follows the getter until the view unmounts. */
	export function setDashboardItemHeader(getter: () => DashboardItemHeader): void;

	/** One block of the page tree. */
	export class Block {
		constructor(options: Record<string, unknown>);
		blockId: string;
		element: string;
		children: Block[];
		[key: string]: any;
	}

	export const blockController: {
		getSelectedBlocks: () => Block[];
		getFirstSelectedBlock: () => Block;
		[key: string]: any;
	};

	export function usePageStore(): any;
	export function useCanvasStore(): any;
	export function useBuilderStore(): any;

	/** A lucide icon by name, as a component, for any surface that takes an icon. */
	export function lucideIcon(name: string): Component;

	/**
	 * Adds a block inside the selected container, after any other selected block,
	 * or at the end of the page, and selects it. Cmd+Z takes it out.
	 */
	export function insertBlock(options: Record<string, unknown>): Block | undefined;

	export type AIChatSuggestion = {
		/** What the button shows. */
		label: string;
		/** What a click puts in the composer, for the user to finish and send. */
		prompt: string;
	};

	/**
	 * Bob's chat panel, for a plugin's own view, such as a dashboard item. It fills its container.
	 *
	 * The chat has no page: Bob works on the site, with the tools and the context of every app's
	 * workspace (the `builder_agent_workspace` hook), and on one page each turn through
	 * `work_on_page`. The user's chats are the same in every plugin. In the editor, open the Chat
	 * tab instead: `useBuilderStore().leftPanelActiveTab = "Chat"`.
	 */
	export const AIChatPanel: DefineComponent<
		{
			suggestions?: AIChatSuggestion[];
			placeholder?: string;
			/** Which of the plugin's places the chat lives at. Builder puts the plugin's name in front: "blog" gives "<plugin>:blog". Defaults to the plugin's one home. */
			home?: string;
		},
		{},
		{},
		{},
		{},
		{},
		{},
		{},
		string,
		{},
		{},
		{},
		/** `actions`: buttons at the end of the panel's header, such as Close. */
		SlotsType<{ actions?: {} }>
	>;

	/**
	 * Share what the view shows with Bob's chat and with agents outside Builder. Call it in the setup of a view
	 * the plugin registers, or of a child of one. Its keys are the `screen_keys` of the Bob workspace of the
	 * plugin's app: Builder refuses any other. `home` names one of the plugin's places, as `AIChatPanel`'s does.
	 */
	export function sharePluginScreen(screenContext: () => Record<string, unknown>, home?: string): void;

	/** Call from a draggable element's dragstart; the canvas inserts the block where it is dropped. */
	export function startBlockDrag(event: DragEvent, options: Record<string, unknown>): void;

	/**
	 * The controls of the property panel. Give one as a `BlockProperty.component`.
	 *
	 * `StylePropertyControl` reads and writes the style named by `propertyKey`, and
	 * `AttributePropertyControl` the attribute. `BasePropertyControl` holds a value
	 * of the plugin's own, through `getModelValue` and `setModelValue`. Each one
	 * draws a text input unless its `component` names another widget:
	 * `OptionToggle`, `ColorInput` or `RangeInput`.
	 */
	export const AttributePropertyControl: Component;
	export const BasePropertyControl: Component;
	export const StylePropertyControl: Component;
	export const ColorInput: Component;
	export const OptionToggle: Component;
	export const RangeInput: Component;

	/** What a plugin stores for the user who opens the editor. It merges at the top level. */
	export type PluginState = {
		get: () => Promise<Record<string, unknown>>;
		set: (state: Record<string, unknown>) => Promise<void>;
		unset: (key: string) => Promise<void>;
	};

	/** The second argument of a plugin's `install(app, context)`. */
	export type PluginContext = {
		name: string;
		label: string;
		version: string;
		state: PluginState;
		/** What the Open button in the plugin's details page runs. */
		setOpenHandler: (handler: () => void) => void;
	};
}

/**
 * Every other module of the editor, by its path under `frontend/src/`: a `.ts`
 * module without its suffix, and a `.vue` module with it. For example,
 * `builder/internal/stores/pageStore` or `builder/internal/components/BlockLayers.vue`.
 *
 * These carry no promise. A change in Builder can break a plugin that imports
 * one, so the imports are untyped. Pin the Builder release the plugin was
 * built against.
 */
declare module "builder/internal/*";
