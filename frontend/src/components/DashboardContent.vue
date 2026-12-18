<template>
	<div class="no-scrollbar flex-1 overflow-auto">
		<section class="m-auto mb-24 flex h-fit w-full max-w-6xl flex-col px-3.5 pt-5 lg:w-3/4 lg:px-0">
			<!-- pages -->
			<div>
				<div v-if="!webPages.data?.length && !searchFilter && !activeFilterCount" class="col-span-full">
					<p class="px-3 text-base text-gray-500">
						{{ __("You don't have any pages yet. Click on the + New button to create a new page.") }}
					</p>
				</div>
				<div v-else-if="!webPages.data?.length" class="col-span-full">
					<p class="px-3 text-base text-gray-500">{{ __("No matching pages found.") }}</p>
				</div>
				<!-- grid -->
				<div class="grid-col grid gap-3 auto-fill-[210px]" v-if="displayType === 'grid'">
					<PageCard
						v-for="page in webPages.data"
						:selected="selectedPages.has(page.name)"
						@click.capture="($event: MouseEvent) => handleClick($event, page)"
						:key="page.page_name"
						:page="page"
						v-on-click-and-hold="() => onHold(page)"></PageCard>
				</div>
				<!-- list -->
				<div v-if="displayType === 'list'">
					<PageListItem
						@click.capture="($event: MouseEvent) => handleClick($event, page)"
						v-for="page in webPages.data"
						:selected="selectedPages.has(page.name)"
						:key="page.page_name"
						:page="page"
						v-on-click-and-hold="() => onHold(page)"></PageListItem>
				</div>
				<!-- tree -->
				<div v-if="displayType === 'tree'">
					<RouteTreeView
						ref="routeTreeRef"
						class="pl-2 pr-3"
						:search-filter="searchFilter"
						:active-folder="builderStore.activeFolder" />
				</div>
			</div>
			<Button
				class="m-auto mt-12 w-fit text-sm"
				@click="loadMore"
				v-if="webPages.data?.length && webPages.hasNextPage && displayType !== 'tree'"
				variant="subtle"
				size="sm">
				{{ __("Load More") }}
			</Button>
		</section>
		<PageActionsDropdown v-if="actionsPage" v-model:open="showPageActions" :page="actionsPage" />
	</div>
</template>

<script setup lang="ts">
import { __ } from "@/translation";
import PageActionsDropdown from "@/components/PageActionsDropdown.vue";
import PageCard from "@/components/PageCard.vue";
import PageListItem from "@/components/PageListItem.vue";
import RouteTreeView from "@/components/RouteTreeView.vue";
import { useDashboardState } from "@/composables/useDashboardState";
import { pagesWithUnpublishedChanges, webPages } from "@/data/webPage";
import vOnClickAndHold from "@/directives/vOnClickAndHold";
import useBuilderStore from "@/stores/builderStore";
import { BuilderPage } from "@/types/doctypes";
import { watchDebounced } from "@vueuse/core";
import { useKeyboardShortcut } from "frappe-ui";
import { useTelemetry } from "@framework/ui/telemetry";
import { onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

const routeTreeRef = ref<InstanceType<typeof RouteTreeView>>();

const { capture } = useTelemetry();
const builderStore = useBuilderStore();
const router = useRouter();
const {
	searchFilter,
	statusFilter,
	accessFilter,
	createdByFilter,
	activeFilterCount,
	orderBy,
	displayType,
	selectionMode,
	selectedPages,
	expandTreeFn,
	collapseTreeFn,
} = useDashboardState();

onActivated(() => {
	builderStore.realtime.doctype_subscribe("Builder Page");
	builderStore.realtime.on("list_update", (e) => {
		if (e.doctype !== "Builder Page") return;
		fetchPages();
		pagesWithUnpublishedChanges.fetch();
	});
	// publishing is the only thing that moves this set, so it skips the list's filters
	pagesWithUnpublishedChanges.fetch();
});

onDeactivated(() => {
	builderStore.realtime.doctype_unsubscribe("Builder Page");
});

onMounted(() => {
	expandTreeFn.value = () => routeTreeRef.value?.expandAll();
	collapseTreeFn.value = () => routeTreeRef.value?.collapseAll();
});

onUnmounted(() => {
	expandTreeFn.value = null;
	collapseTreeFn.value = null;
});

const orderMap = {
	creation: "creation desc",
	modified: "modified desc",
	alphabetically_a_z: "page_title asc",
	alphabetically_z_a: "page_title desc",
};

let freshlyMounted = true;
onActivated(() => {
	capture("builder_dashboard_page_visited");
	// the dashboard is kept alive — refresh the list when returning to it so
	// pages created elsewhere (e.g. from a template) show up without a reload
	if (!freshlyMounted) {
		fetchPages();
	}
	freshlyMounted = false;
});

watch(
	() => builderStore.activeFolder,
	() => fetchPages(),
);

watch(displayType, () => fetchPages());

// remove selection mode when the escape key is pressed
useKeyboardShortcut({
	combo: "Escape",
	description: __("Deselect Pages"),
	group: __("Dashboard"),
	// an always-on Escape is preventDefault-ed here, which stops menus from dismissing
	enabled: selectionMode,
	handler: () => {
		selectedPages.value.clear();
		selectionMode.value = false;
	},
});

const statusFilters: Partial<Record<typeof statusFilter.value, object>> = {
	live: { published: 1 },
	staging: { staging: 1 },
	draft: { published: 0, staging: 0 },
	// draft pages carry draft_blocks too, and search owns the OR group, so this reuses the names lookup
	get unpublished_changes() {
		return {
			name: ["in", (pagesWithUnpublishedChanges.data || []).map((page: { name: string }) => page.name)],
		};
	},
};

const accessFilters: Partial<Record<typeof accessFilter.value, object>> = {
	public: { authenticated_access: 0 },
	protected: { authenticated_access: 1 },
};

const fetchPages = () => {
	const filters = {
		is_template: 0,
	} as any;
	if (displayType.value !== "tree") {
		Object.assign(filters, statusFilters[statusFilter.value], accessFilters[accessFilter.value]);
		if (createdByFilter.value) {
			filters["owner"] = createdByFilter.value;
		}
	}
	const orFilters = {} as any;
	if (searchFilter.value) {
		orFilters["page_title"] = ["like", `%${searchFilter.value}%`];
		orFilters["route"] = ["like", `%${searchFilter.value}%`];
	}
	if (builderStore.activeFolder) {
		filters["project_folder"] = builderStore.activeFolder;
	}

	webPages.update({
		filters,
		orFilters,
		orderBy: orderMap[orderBy.value],
	});
	webPages.fetch();
};

const loadMore = () => {
	webPages.next();
};

const firstHold = ref(false);
const actionsPage = ref<BuilderPage | null>(null);
const showPageActions = ref(false);

const handleClick = (e: MouseEvent, page: BuilderPage) => {
	if (selectionMode.value) {
		e.preventDefault();
		e.stopPropagation();
		if (firstHold.value) {
			firstHold.value = false;
			return;
		}
		if (e.shiftKey) {
			const pages = webPages.data || [];
			// select all pages between the last selected page and the current page
			const lastSelectedPage = selectedPages.value.size
				? pages.find((p: BuilderPage) => p.name === Array.from(selectedPages.value)[0])
				: null;
			if (lastSelectedPage) {
				const lastSelectedPageIndex = pages.indexOf(lastSelectedPage);
				const currentPageIndex = pages.indexOf(page);
				const start = Math.min(lastSelectedPageIndex, currentPageIndex);
				const end = Math.max(lastSelectedPageIndex, currentPageIndex);
				for (let i = start; i <= end; i++) {
					const p = pages[i];
					selectedPages.value.add(p.name);
				}
			}
		} else if (e.ctrlKey || e.metaKey) {
			togglePageSelection(page);
		} else {
			selectedPages.value.clear();
			togglePageSelection(page);
		}
	} else if (builderStore.isSmallScreen) {
		// the editor does not open on a small screen, so a tap opens the preview
		e.preventDefault();
		e.stopPropagation();
		// the finger that held the page lifts while its actions are open
		if (!showPageActions.value) router.push({ name: "preview", params: { pageId: page.name } });
	} else {
		capture("builder_page_opened", { page_name: page.page_name });
	}
};

// a hold on a phone opens the page's actions, as its "…" does
const onHold = (page: BuilderPage) => {
	if (!builderStore.isSmallScreen) return enableSelectionMode(page);
	actionsPage.value = page;
	showPageActions.value = true;
};

const enableSelectionMode = (page: BuilderPage) => {
	selectionMode.value = true;
	firstHold.value = true;
	togglePageSelection(page);
};

const togglePageSelection = (page: BuilderPage) => {
	if (selectedPages.value.has(page.name)) {
		selectedPages.value.delete(page.name);
	} else {
		selectedPages.value.add(page.name);
	}
	// Disable selection mode if no pages are selected
	if (!selectedPages.value.size) {
		selectionMode.value = false;
	}
};

watch(
	() => pagesWithUnpublishedChanges.data,
	() => {
		if (statusFilter.value === "unpublished_changes") fetchPages();
	},
);

watchDebounced([searchFilter, statusFilter, accessFilter, createdByFilter, orderBy], fetchPages, {
	debounce: 300,
	immediate: true,
});
</script>
