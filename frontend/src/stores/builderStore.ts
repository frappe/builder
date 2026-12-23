import { __ } from "@/translation";
import BlockContextMenu from "@/components/BlockContextMenu.vue";
import type { AISetupState, AITurnRequest } from "@/components/ai/types";
import { builderSettings } from "@/data/builderSettings";
import { BuilderSettings } from "@/types/doctypes";
import { editorDemo } from "@/utils/editorDemo";
import { isMounted } from "@/utils/frappePage";
import RealTimeHandler from "@/utils/realtimeHandler";
import { breakpointsTailwind, useBreakpoints, useDark, useStorage } from "@vueuse/core";
import { createResource, toast } from "frappe-ui";
import { useTelemetry } from "@framework/ui/telemetry";
import { defineStore } from "pinia";
import BlockLayers from "./components/BlockLayers.vue";

const { capture } = useTelemetry();
const belowLgBreakpoint = useBreakpoints(breakpointsTailwind).smaller("lg");
// Cloud Settings is enabled on Frappe Cloud v2 sites only
const isCloudV2Site = Boolean(window.cloud_settings?.enabled);

declare global {
	interface Window {
		is_fc_site?: boolean | string;
		is_read_only_mode?: boolean | string;
	}
}

const useBuilderStore = defineStore("builderStore", {
	state: () => ({
		activeLayers: <InstanceType<typeof BlockLayers> | null>null,
		blockContextMenu: <InstanceType<typeof BlockContextMenu> | null>null,
		propertyFilter: <string | null>null,
		mode: <BuilderMode>"select", // check setEvents in BuilderCanvas for usage
		lastMode: <BuilderMode>"select",
		autoSave: true,
		showSearchBlock: false,
		builderLayout: {
			rightPanelWidth: 275,
			leftPanelWidth: 300,
			scriptEditorHeight: 300,
			optionsPanelWidth: 57,
		},
		leftPanelActiveTab: <LeftSidebarTabOption>(
			(isCloudV2Site || (isMounted && !editorDemo) ? "Chat" : "Layers")
		),
		// Bob's panel on the dashboard; in the editor it is the left panel's Chat tab
		showBob: useStorage("showBob", isCloudV2Site),
		showRightPanel: <boolean>true,
		showLeftPanel: <boolean>true,
		showVersionHistory: <boolean>false,
		showHTMLDialog: false,
		openClientScript: <string | null>null,
		showDataScriptDialog: <"page" | null>null,
		showBlockTemplateDialog: false,
		showTokenManager: false,
		shortcutsModalOpen: false,
		realtime: new RealTimeHandler(),
		readOnlyMode: false,
		// An AI build is streaming onto the canvas: the server owns the draft, so the
		// editor's autosave must stand down (it would persist the partial preview).
		aiBuildingCanvas: false,
		// counts Bob's server edits, so an autosave queued before one stands down
		aiEditEpoch: 0,
		// site-level maintenance/migration state, not the editor's edit lock
		isSiteInReadOnlyMode: window.is_read_only_mode === "True",
		viewers: <UserInfo[]>[],
		isFCSite: window.is_fc_site === "True" ? true : false,
		activeFolder: useStorage("activeFolder", ""),
		isDark: useDark({
			attribute: "data-theme",
		}),
		canvasDarkMode: useStorage("canvasDarkMode", false),
		showSettingsDialog: false,
		settingsActiveTab: useStorage("settingsActiveTab", "page_general"),
		openImageUpload: false,
		// Set from ai_setup_state: a provider carrying its own key (Anthropic, a
		// self-hosted gateway) is enough on its own, and the shared OpenRouter key in
		// Builder Settings is the only thing the client can see for itself.
		// null until the server answers; false means "asked, not configured"
		aiConfigured: <boolean | null>null,
		// the user's own choice, saved on the server: Bob's finished edits publish themselves
		aiAutoPublish: false,
		// text for Bob's composer, set by another panel; the chat takes it and clears it
		aiPromptDraft: <string | null>null,
		// a turn for Bob to start on a page another screen opened, like onboarding's "Describe your
		// website"; the chat takes it and starts it once that page has loaded
		aiTurnRequest: <AITurnRequest | null>null,
	}),
	getters: {
		isSmallScreen(): boolean {
			return belowLgBreakpoint.value;
		},
		isAIEnabled(): boolean {
			return !!this.aiConfigured || !!builderSettings.doc?.ai_api_key;
		},
		// unknown until a positive signal or the server's verdict arrives
		isAIStateKnown(): boolean {
			return this.aiConfigured !== null || this.isAIEnabled;
		},
	},
	actions: {
		async refreshAIState() {
			const state = (await createResource({ url: "builder.ai.api.ai_setup_state" })
				.submit()
				.catch(() => null)) as AISetupState | null;
			this.aiConfigured = !!state?.configured;
			if (state) this.aiAutoPublish = !!state.auto_publish;
			return state;
		},
		async setAIAutoPublish(on: boolean) {
			const previous = this.aiAutoPublish;
			this.aiAutoPublish = on;
			await createResource({ url: "builder.ai.api.set_auto_publish" })
				.submit({ on })
				.catch((error: unknown) => {
					this.aiAutoPublish = previous;
					throw error;
				});
		},
		toggleReadOnlyMode(readonly: boolean | null = null) {
			this.readOnlyMode = readonly ?? !this.readOnlyMode;
		},
		setHomePage(route: string) {
			return builderSettings.setValue
				.submit({
					home_page: route,
				})
				.then(() => {
					capture("builder_homepage_set");
					toast.success(__("Homepage set successfully"));
				});
		},
		unsetHomePage() {
			return builderSettings.setValue
				.submit({
					home_page: "",
				})
				.then(() => {
					capture("builder_homepage_unset");
					toast.success(__("This page will no longer be the homepage"));
				});
		},
		updateBuilderSettings(key: keyof BuilderSettings, value: any) {
			return builderSettings.setValue
				.submit({
					[key]: value,
				})
				.then(() => {
					builderSettings.reload();
				});
		},
		openBuilderSettings(tab?: string) {
			if (editorDemo) {
				toast.info(__("Settings are not part of the demo"));
				return;
			}
			if (tab) {
				this.settingsActiveTab = tab;
			}
			this.showSettingsDialog = true;
		},
	},
});

export default useBuilderStore;
