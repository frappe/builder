<template>
	<div class="flex h-full flex-col overflow-hidden">
		<!-- inline preview of a single template page -->
		<TemplatePreview
			v-if="previewPage"
			:page="previewPage"
			@close="previewPage = null"
			@select="useTemplate"></TemplatePreview>
		<template v-else>
			<!-- header; pt-5 in group view lines the back button up with the preview header's -->
			<div class="px-8 pb-4 pr-5" :class="activeGroup ? 'pt-5' : 'pt-7'">
				<Button
					v-if="activeGroup"
					icon-left="lucide-arrow-left"
					variant="ghost"
					class="-ml-3 mb-5"
					@click="selectedGroup = ''">
					{{ __("Back to all templates") }}
				</Button>
				<div class="mb-2 flex flex-col gap-2">
					<div class="flex items-center justify-between">
						<h2 class="text-xl-semibold leading-none text-ink-gray-9">{{ heading }}</h2>
						<Button
							v-if="activeGroup"
							variant="subtle"
							:loading="importingAll"
							icon-left="lucide-copy-plus"
							@click="importAll">
							{{ __("Use all {0} pages", [activeGroup?.pages.length ?? 0]) }}
						</Button>
					</div>
					<p v-if="activeGroup?.description" class="max-w-2xl text-sm leading-relaxed text-ink-gray-5">
						{{ activeGroup.description }}
					</p>
					<p v-else-if="!activeGroup" class="text-p-sm text-ink-gray-5">
						{{ props.subtitle }}
					</p>
				</div>
			</div>

			<!-- pages within the selected group -->
			<TemplatePageGrid
				v-if="activeGroup"
				:group="activeGroup"
				:loading="Boolean(templateGroups.loading)"
				@select="useTemplate"
				@blank="createBlankPage('template_group')"
				@edit="editTemplate"
				@preview="previewTemplate"></TemplatePageGrid>

			<!-- gallery: blank page + a preview card per template group -->
			<div v-else class="no-scrollbar flex-1 overflow-y-auto px-8 pb-8">
				<div v-if="templateGroups.loading && !groups.length" class="grid gap-3 auto-fill-[190px]">
					<div v-for="i in 6" :key="i" class="flex flex-col gap-2">
						<div class="aspect-video w-full animate-pulse rounded-6 bg-surface-gray-2"></div>
						<div class="h-3.5 w-2/3 animate-pulse rounded-4 bg-surface-gray-2"></div>
					</div>
				</div>
				<div v-else class="flex flex-col gap-5">
					<div v-if="categories.length" class="flex flex-wrap gap-2">
						<Button
							v-for="category in ['', ...categories]"
							:key="category"
							:variant="selectedCategory === category ? 'subtle' : 'outline'"
							:label="category || __('All')"
							:class="{ 'border border-transparent': selectedCategory === category }"
							@click="selectedCategory = category" />
					</div>
					<div class="grid gap-x-4 gap-y-5 auto-fill-[190px]">
						<BlankPageCard :label="__('Start from scratch')" @click="createBlankPage('gallery')" />
						<TemplateGroupCard
							v-for="group in filteredGroups"
							:key="group.name"
							:group="group"
							@select="(group: TemplateGroup) => (selectedGroup = group.name)"
							@preview="previewTemplate"></TemplateGroupCard>
					</div>
				</div>
			</div>
		</template>
	</div>
</template>

<script setup lang="ts">
import { markNewPage } from "@/components/ai/newPage";
import { __ } from "@/translation";
import { useDashboardState } from "@/composables/useDashboardState";
import builderProjectFolder from "@/data/builderProjectFolder";
import { existingFolder, notifyPagesChanged } from "@/utils/pageActions";
import { templateGroups } from "@/data/webPage";
import router from "@/router";
import { isMounted as isFrappePage } from "@/utils/frappePage";
import useBuilderStore from "@/stores/builderStore";
import usePageStore from "@/stores/pageStore";
import { TemplateGroup, TemplatePageSummary } from "@/types/template";
import { Button, createResource, toast } from "frappe-ui";
import { useTelemetry } from "@framework/ui/telemetry";
import { computed, onMounted, ref, watch } from "vue";
import BlankPageCard from "./BlankPageCard.vue";
import TemplateGroupCard from "./TemplateGroupCard.vue";
import TemplatePageGrid from "./TemplatePageGrid.vue";
import TemplatePreview from "./TemplatePreview.vue";

const props = withDefaults(
	defineProps<{
		heading?: string;
		subtitle?: string;
		// cap the number of template groups shown (0 = show all); the blank tile is extra
		maxGroups?: number;
	}>(),
	{
		heading: __("New page"),
		subtitle: __("Start from a blank page or pick a template."),
		maxGroups: 0,
	},
);

const { showTemplatesDialog, lastTemplateGroup, templateCategoryFilter } = useDashboardState();
const builderStore = useBuilderStore();
const pageStore = usePageStore();
const { capture } = useTelemetry();

// "" = top-level gallery; a group name = drilled into that group's pages.
// persisted so reopening the picker lands on the last template you viewed.
const selectedGroup = lastTemplateGroup;

const groups = computed<TemplateGroup[]>(() => templateGroups.data || []);
const visibleGroups = computed<TemplateGroup[]>(() =>
	props.maxGroups > 0 ? groups.value.slice(0, props.maxGroups) : groups.value,
);
const categories = computed<string[]>(() => {
	const seen = new Set<string>();
	for (const group of visibleGroups.value) {
		for (const category of group.categories || []) seen.add(category);
	}
	return [...seen];
});

// "" = All; reset if the stored category disappears from a loaded catalog
const selectedCategory = templateCategoryFilter;
watch(
	categories,
	() => {
		if (
			categories.value.length &&
			selectedCategory.value &&
			!categories.value.includes(selectedCategory.value)
		) {
			selectedCategory.value = "";
		}
	},
	{ immediate: true },
);

const filteredGroups = computed<TemplateGroup[]>(() =>
	selectedCategory.value
		? visibleGroups.value.filter((group) => group.categories?.includes(selectedCategory.value))
		: visibleGroups.value,
);

const activeGroup = computed<TemplateGroup | null>(
	() => groups.value.find((group) => group.name === selectedGroup.value) || null,
);
const heading = computed(() => activeGroup.value?.title || props.heading);

const previewPage = ref<TemplatePageSummary | null>(null);
const previewTemplate = (page: TemplatePageSummary) => {
	previewPage.value = page;
	capture("builder_page_template_previewed", {
		template_page: page.name,
		template_group: page.template_group,
		source: page.live_url ? "hub" : "local",
	});
};

onMounted(() => {
	// revalidate on mount — the cache (IndexedDB-backed) renders instantly
	// but goes stale when new template groups are synced on migrate
	if (!templateGroups.loading) {
		templateGroups.fetch();
	}
});

const createBlankPage = (source: "gallery" | "template_group" = "gallery") => {
	capture("builder_blank_page_selected", { source });
	showTemplatesDialog.value = false;
	router.push({ name: "builder", params: { pageId: "new" } });
};

// from the editor a new page joins the open page's folder, from the dashboard the selected one
const targetFolder = () =>
	router.currentRoute.value.name === "builder"
		? pageStore.activePage?.project_folder
		: builderStore.activeFolder;

const creatingPage = ref(false);
const useTemplate = (page: TemplatePageSummary) => {
	if (creatingPage.value) return;
	creatingPage.value = true;
	const promise = existingFolder(targetFolder())
		.then((folder) =>
			createResource({ url: "builder.api.create_page_from_template" }).submit({
				template_page: page.name,
				project_folder: folder || undefined,
			}),
		)
		.then((newPageName: string) => {
			capture("builder_page_template_used", {
				page: newPageName,
				template_page: page.name,
				template_group: page.template_group,
				source: page.live_url ? "hub" : "local",
			});
			showTemplatesDialog.value = false;
			markNewPage(newPageName);
			router.push({ name: "builder", params: { pageId: newPageName }, force: true });
			pageStore.setPage(newPageName);
		});
	toast.promise(promise, {
		loading: __("Creating page from template..."),
		success: () => __("Page created"),
		error: () => __("Could not create page from template"),
	});
	promise.finally(() => {
		creatingPage.value = false;
	});
};

const importingAll = ref(false);
const importAll = () => {
	if (importingAll.value || !activeGroup.value) return;
	importingAll.value = true;
	const promise = createResource({
		url: "builder.api.import_template_group",
	})
		.submit({ template_group: activeGroup.value.name })
		.then(({ folder, pages }: { folder: string; pages: string[] }) => {
			capture("builder_template_group_imported", {
				pages,
				template_group: activeGroup.value!.name,
				page_count: pages.length,
			});
			showTemplatesDialog.value = false;
			builderProjectFolder.reload();
			notifyPagesChanged();
			builderStore.activeFolder = folder;
			builderStore.leftPanelActiveTab =
				isFrappePage && router.currentRoute.value.name === "persona-survey" ? "Chat" : "Layers";
			router.push({ name: "builder", params: { pageId: pages[0] }, force: true });
			pageStore.setPage(pages[0]);
		});
	toast.promise(promise, {
		loading: __("Adding all pages..."),
		success: () => __("All pages added"),
		error: () => __("Could not add pages"),
	});
	promise.finally(() => {
		importingAll.value = false;
	});
};

const editTemplate = (page: TemplatePageSummary) => {
	showTemplatesDialog.value = false;
	router.push({ name: "builder", params: { pageId: page.name } });
};
</script>
