import useBuilderStore from "@/stores/builderStore";
import { ref } from "vue";

export const SEARCH_TAB = "Search";

// bumped by the tab's shortcut and button, so the Find input takes focus even when the tab is already open
export const focusRequests = ref(0);

// the shortcut also brings back hidden panels, as the search popup it replaces showed over them
export function openSearchPanel() {
	const builderStore = useBuilderStore();
	builderStore.showLeftPanel = true;
	builderStore.leftPanelActiveTab = SEARCH_TAB;
	builderStore.showTokenManager = false;
	focusRequests.value++;
}
