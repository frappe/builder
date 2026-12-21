import useBuilderStore from "@/stores/builderStore";
import { computed } from "vue";
import { useRoute } from "vue-router";

/** Where Bob's one chat panel sits, and whether it is open. In the editor it is the left panel's
 * Chat tab, as before. On the dashboard it docks on the right. */
export function useBobPanel() {
	const builderStore = useBuilderStore();
	const route = useRoute();

	const isInEditor = computed(() => route.name === "builder");
	const isOnDashboard = computed(() => route.name === "home" || route.name === "dashboard-item");
	const isOpen = computed(() => {
		if (isInEditor.value) return builderStore.showLeftPanel && builderStore.leftPanelActiveTab === "Chat";
		return isOnDashboard.value && builderStore.showBob;
	});
	// the slot each screen keeps for the panel, which moves there with its chat and running turn
	const slot = computed(() => {
		if (isInEditor.value) return "#editor-bob-slot";
		return isOnDashboard.value ? "#dashboard-bob-slot" : "";
	});

	const open = () => {
		if (!isInEditor.value) return (builderStore.showBob = true);
		builderStore.showLeftPanel = true;
		builderStore.leftPanelActiveTab = "Chat";
	};
	const toggle = () => {
		if (!isOpen.value) return open();
		if (isInEditor.value) builderStore.leftPanelActiveTab = "Layers";
		else builderStore.showBob = false;
	};

	return { isInEditor, isOpen, slot, open, toggle };
}
