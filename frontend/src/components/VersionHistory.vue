<template>
	<div class="flex h-full flex-col bg-surface-base">
		<!-- header -->
		<div class="flex items-center justify-between border-b border-outline-gray-2 px-3 py-2.5">
			<div class="flex items-center gap-1.5">
				<Button variant="ghost" size="sm" icon="lucide-chevron-left" @click="close" />
				<span class="text-base font-medium text-ink-gray-8">{{ __("Version History") }}</span>
			</div>
			<Button
				variant="ghost"
				size="sm"
				icon="lucide-bookmark-plus"
				:loading="saving"
				:tooltip="__('Save current version')"
				@click="toggleSaveRow" />
		</div>

		<!-- a page-only restore left older tokens or scripts on this page -->
		<div v-if="hasPageOverrides" class="flex items-center gap-2 border-b border-outline-gray-2 px-3 py-2.5">
			<span class="flex-1 text-p-xs text-ink-gray-6">
				{{ __("This page uses tokens or scripts from an older version.") }}
			</span>
			<Button size="sm" :label="__('Use current')" :loading="removingOverrides" @click="useCurrent" />
		</div>

		<!-- name + save current version -->
		<div v-if="showSaveRow" class="flex items-center gap-2 border-b border-outline-gray-2 px-3 py-2.5">
			<TextInput
				ref="labelInput"
				v-model="newLabel"
				type="text"
				:placeholder="__('Name this version (optional)')"
				class="flex-1"
				@keydown.enter="saveLabeledVersion" />
			<Button variant="solid" size="sm" :loading="saving" :label="__('Save')" @click="saveLabeledVersion" />
		</div>

		<!-- list -->
		<div class="no-scrollbar flex-1 overflow-y-auto p-2">
			<div
				v-if="!snapshots.data?.length && !snapshots.loading && !showPublishedVersion"
				class="px-2 pt-10 text-center text-p-sm text-ink-gray-4">
				{{
					__(
						"No saved versions yet. A version is captured every time you publish, or when you save one manually.",
					)
				}}
			</div>

			<template v-else>
				<!-- current (working draft) -->
				<button
					class="group flex w-full items-center gap-2.5 rounded-4 px-3 py-2 text-left"
					:class="canvasStore.previewSnapshotName === null ? 'bg-surface-gray-3' : 'hover:bg-surface-gray-2'"
					@click="canvasStore.clearVersionPreview()">
					<span class="mt-1.5 h-2 w-2 shrink-0 self-start rounded-full bg-gray-400" />
					<div class="flex min-w-0 flex-1 flex-col">
						<span class="truncate text-p-sm font-medium text-ink-gray-8">{{ __("Current version") }}</span>
						<span class="truncate text-p-xs text-ink-gray-5">
							{{ __("Working draft · unpublished changes") }}
						</span>
					</div>
				</button>

				<!-- live published version, for pages published before any snapshot existed -->
				<button
					v-if="showPublishedVersion"
					class="group flex w-full items-center gap-2.5 rounded-4 px-3 py-2 text-left"
					:class="
						canvasStore.previewSnapshotName === PUBLISHED_VERSION
							? 'bg-surface-gray-3'
							: 'hover:bg-surface-gray-2'
					"
					@click="previewPublished">
					<span class="mt-1.5 h-2 w-2 shrink-0 self-start rounded-full bg-green-500" />
					<div class="flex min-w-0 flex-1 flex-col">
						<span class="truncate text-p-sm text-ink-gray-8">{{ __("Published version") }}</span>
						<span class="truncate text-p-xs text-ink-gray-5">
							<UseTimeAgo
								v-if="pageStore.activePage?.published_at"
								v-slot="{ timeAgo }"
								:time="dayjsLocal(pageStore.activePage.published_at).toDate()">
								{{ timeAgo }}
							</UseTimeAgo>
							<template v-else>{{ __("Currently live") }}</template>
						</span>
					</div>
					<Button
						class="shrink-0 opacity-0 group-hover:opacity-100"
						:class="{ '!opacity-100': canvasStore.previewSnapshotName === PUBLISHED_VERSION }"
						variant="subtle"
						size="sm"
						icon="lucide-rotate-ccw"
						:tooltip="__('Restore this version as your draft')"
						:loading="restoringName === PUBLISHED_VERSION"
						@click.stop="restorePublished" />
				</button>

				<!-- saved versions -->
				<button
					v-for="snapshot in snapshots.data"
					:key="snapshot.name"
					class="group flex w-full items-center gap-2.5 rounded-4 px-3 py-2 text-left"
					:class="
						canvasStore.previewSnapshotName === snapshot.name
							? 'bg-surface-gray-3'
							: 'hover:bg-surface-gray-2'
					"
					@click="canvasStore.previewVersion(snapshot.name)">
					<span
						class="mt-1.5 h-2 w-2 shrink-0 self-start rounded-full"
						:class="SNAPSHOT_DOTS[snapshot.snapshot_type as string] || 'bg-green-500'" />
					<div class="flex min-w-0 flex-1 flex-col">
						<span class="truncate text-p-sm text-ink-gray-8">
							<template v-if="snapshot.label">{{ snapshot.label }}</template>
							<UseTimeAgo v-else v-slot="{ timeAgo }" :time="dayjsLocal(snapshot.creation).toDate()">
								{{ timeAgo }}
							</UseTimeAgo>
						</span>
						<span class="truncate text-p-xs text-ink-gray-5">
							<UseTimeAgo
								v-if="snapshot.label"
								v-slot="{ timeAgo }"
								:time="dayjsLocal(snapshot.creation).toDate()">
								{{ timeAgo }}
							</UseTimeAgo>
							<template v-else>{{ getTypeLabel(snapshot.snapshot_type) }}</template>
						</span>
					</div>
					<Button
						class="shrink-0 opacity-0 group-hover:opacity-100"
						:class="{ '!opacity-100': canvasStore.previewSnapshotName === snapshot.name }"
						variant="subtle"
						size="sm"
						icon="lucide-rotate-ccw"
						:tooltip="__('Restore this version as your draft')"
						@click.stop="restore(snapshot)" />
					<Avatar
						class="shrink-0"
						:shape="'circle'"
						:image="user(snapshot.owner).image"
						:label="user(snapshot.owner).fullname"
						size="sm"
						:title="user(snapshot.owner).fullname" />
				</button>
			</template>
		</div>
		<RestoreVersionDialog v-model="showRestoreDialog" :snapshot="restoreTarget" />
	</div>
</template>

<script setup lang="ts">
import RestoreVersionDialog from "@/components/Modals/RestoreVersionDialog.vue";
import builderTokens from "@/data/builderToken";
import { __ } from "@/translation";
import useBuilderStore from "@/stores/builderStore";
import useCanvasStore from "@/stores/canvasStore";
import usePageStore from "@/stores/pageStore";
import { BuilderSnapshot, BuilderToken } from "@/types/doctypes";
import { getUserInfo } from "@/usersInfo";
import { saveVersion } from "@/utils/dialogs";
import { UseTimeAgo } from "@vueuse/components";
import { Avatar, Button, createListResource, dayjsLocal, TextInput } from "frappe-ui";
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";

const builderStore = useBuilderStore();
const canvasStore = useCanvasStore();
const pageStore = usePageStore();

const newLabel = ref("");
const saving = ref(false);
const showSaveRow = ref(false);
const restoringName = ref<string | null>(null);
const restoreTarget = ref<string | null>(null);
const showRestoreDialog = ref(false);
const removingOverrides = ref(false);
const labelInput = ref<InstanceType<typeof TextInput> | null>(null);

const user = (email: string) => getUserInfo(email || "Administrator");

// virtual entry for the live published blocks; shown until a real publish snapshot exists
const PUBLISHED_VERSION = "__published__";

const showPublishedVersion = computed(() => {
	const page = pageStore.activePage;
	if (!page?.published || !page.blocks) return false;
	return !(snapshots.data || []).some((s: BuilderSnapshot) => s.snapshot_type === "Publish");
});

function previewPublished() {
	canvasStore.previewVersionBlocks(pageStore.activePage?.blocks as string, PUBLISHED_VERSION);
}

async function restorePublished() {
	restoringName.value = PUBLISHED_VERSION;
	try {
		await pageStore.revertChanges();
	} finally {
		restoringName.value = null;
	}
}

const snapshots = createListResource({
	doctype: "Builder Snapshot",
	fields: ["name", "label", "snapshot_type", "creation", "owner"],
	filters: {
		reference_doctype: "Builder Page",
		reference_name: pageStore.selectedPage as string,
		// AI revert snapshots are surfaced in the chat panel, not here.
		snapshot_type: ["!=", "AI"],
	},
	orderBy: "creation desc",
	pageLength: 100,
	auto: true,
});

// reload for the active page (the panel can outlive a page switch)
watch(
	() => pageStore.selectedPage,
	(page) => {
		if (!page) return;
		snapshots.filters = {
			reference_doctype: "Builder Page",
			reference_name: page as string,
			snapshot_type: ["!=", "AI"],
		};
		snapshots.reload();
	},
);

// instantly refresh the list whenever a new version is created (publish or manual save)
watch(
	() => pageStore.snapshotsVersion,
	() => snapshots.reload(),
);

// closing the panel must always exit the preview (restores edit mode)
function close() {
	canvasStore.clearVersionPreview();
	builderStore.showVersionHistory = false;
}

// safety net: never leave a dangling read-only preview if unmounted any other way
onBeforeUnmount(() => canvasStore.clearVersionPreview());

function toggleSaveRow() {
	showSaveRow.value = !showSaveRow.value;
	if (showSaveRow.value) nextTick(() => labelInput.value?.focus());
}

async function saveLabeledVersion() {
	if (saving.value) return;
	saving.value = true;
	try {
		await saveVersion(newLabel.value.trim() || undefined);
		newLabel.value = "";
		showSaveRow.value = false;
		await snapshots.reload();
	} finally {
		saving.value = false;
	}
}

// a restore auto-saves the draft it replaces; gray keeps it apart from manual saves and publishes
const SNAPSHOT_DOTS: Record<string, string> = { Manual: "bg-blue-500", Auto: "bg-gray-400" };
const getTypeLabel = (type?: string) => (type === "Auto" ? __("Auto-saved") : type || __("Version"));

function restore(snapshot: BuilderSnapshot) {
	restoreTarget.value = snapshot.name;
	showRestoreDialog.value = true;
}

// a page-only restore points the page at token and script copies
const hasPageOverrides = computed(() => {
	const blocks = pageStore.activePage?.draft_blocks || pageStore.activePage?.blocks || "";
	return (
		builderTokens.data?.some((token: BuilderToken) => token.copy_of && blocks.includes(`--${token.name}`)) ||
		pageStore.activePageScripts.some((script) => script.owner_page)
	);
});

async function useCurrent() {
	removingOverrides.value = true;
	try {
		await pageStore.removePageOverrides();
	} finally {
		removingOverrides.value = false;
	}
}
</script>
