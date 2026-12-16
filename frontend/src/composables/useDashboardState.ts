import { useStorage } from "@vueuse/core";
import { computed, ref, Ref } from "vue";

const searchFilter = ref("");
const selectionMode = ref(false);
const selectedPages = ref(new Set<string>());
const treeExpanded = ref(true);
const showTemplatesDialog = ref(false);
// apart from builderStore.showSettingsDialog: the kept-alive dashboard must not open its dialog over the editor
const showSettingsDialog = ref(false);

// remembers the template group the picker was last drilled into ("" = gallery)
const lastTemplateGroup = useStorage("lastTemplateGroup", "") as Ref<string>;

// active category filter in the template gallery ("" = All)
const templateCategoryFilter = useStorage("templateCategoryFilter", "") as Ref<string>;

const displayType = useStorage("displayType", "grid") as Ref<"grid" | "list" | "tree">;
// a fresh key: values saved under the old "typeFilter" key (published/unpublished) no longer exist
const statusFilter = useStorage("pageStatusFilter", "") as Ref<
	"" | "all" | "live" | "staging" | "draft" | "unpublished_changes"
>;
const accessFilter = useStorage("pageAccessFilter", "all") as Ref<"all" | "public" | "protected">;
const createdByFilter = useStorage("pageCreatedByFilter", "") as Ref<string>;
const activeFilterCount = computed(
	() =>
		[
			!["", "all"].includes(statusFilter.value),
			accessFilter.value !== "all",
			Boolean(createdByFilter.value),
		].filter(Boolean).length,
);
const orderBy = useStorage("orderBy", "creation") as Ref<
	"creation" | "modified" | "alphabetically_a_z" | "alphabetically_z_a"
>;

const expandTreeFn = ref<(() => void) | null>(null);
const collapseTreeFn = ref<(() => void) | null>(null);

export function useDashboardState() {
	return {
		searchFilter,
		selectionMode,
		selectedPages,
		treeExpanded,
		showTemplatesDialog,
		showSettingsDialog,
		lastTemplateGroup,
		templateCategoryFilter,
		displayType,
		statusFilter,
		accessFilter,
		createdByFilter,
		activeFilterCount,
		orderBy,
		expandTreeFn,
		collapseTreeFn,
	};
}
