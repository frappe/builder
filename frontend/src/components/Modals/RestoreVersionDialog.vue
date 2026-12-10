<template>
	<Dialog v-model="open" :title="__('Restore this version')" size="lg" :actions="actions">
		<template #default>
			<div class="flex flex-col gap-4">
				<p class="text-p-base text-ink-gray-7">
					{{
						__("This loads the version into your draft. Your live page does not change until you publish.")
					}}
				</p>
				<div v-if="loading" class="flex justify-center py-4">
					<LoadingIndicator class="h-4 w-4 text-ink-gray-5" />
				</div>
				<template v-else-if="changes.length">
					<div class="flex flex-col gap-2">
						<span class="text-sm font-medium text-ink-gray-8">
							{{ __("These shared items changed since this version") }}
						</span>
						<div
							v-for="change in changes"
							:key="`${change.type}-${change.name}`"
							class="flex items-center justify-between gap-3 rounded-4 bg-surface-gray-2 px-3 py-2">
							<div class="flex min-w-0 flex-col">
								<span class="truncate text-p-sm text-ink-gray-8">{{ change.label }}</span>
								<span class="text-p-xs text-ink-gray-5">{{ getChangeType(change) }}</span>
							</div>
							<span class="shrink-0 text-p-xs text-ink-gray-5">{{ getPagesLabel(change) }}</span>
						</div>
					</div>
					<RadioGroup v-model="shared" padded>
						<Radio
							value="this_page"
							:label="__('Only this page')"
							:description="__('Other pages keep the current tokens and scripts.')" />
						<Radio
							value="all_pages"
							:label="__('All pages')"
							:description="__('Every page that uses these items changes. Live pages change now.')" />
					</RadioGroup>
				</template>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import Dialog from "@/components/Controls/Dialog.vue";
import usePageStore from "@/stores/pageStore";
import { __ } from "@/translation";
import type { RestoreChange, SharedRestore } from "@/types/pageVersion";
import { LoadingIndicator, Radio, RadioGroup } from "frappe-ui";
import { computed, ref, watch } from "vue";

const props = defineProps<{ snapshot: string | null }>();
const open = defineModel<boolean>({ default: false });

const pageStore = usePageStore();
const changes = ref<RestoreChange[]>([]);
const loading = ref(false);
const restoring = ref(false);
const shared = ref<SharedRestore>("this_page");

const CHANGE_TYPES: Record<RestoreChange["type"], string> = {
	token: __("Token"),
	script: __("Script"),
};

watch(open, async (isOpen) => {
	if (!isOpen || !props.snapshot) return;
	changes.value = [];
	shared.value = "this_page";
	loading.value = true;
	try {
		changes.value = await pageStore.getRestorePlan(props.snapshot);
	} finally {
		loading.value = false;
	}
});

const getChangeType = (change: RestoreChange) =>
	change.live === null ? __("{0}, deleted", [CHANGE_TYPES[change.type]]) : CHANGE_TYPES[change.type];

const getPagesLabel = (change: RestoreChange) =>
	change.other_pages ? __("Used by {0} other pages", [change.other_pages]) : __("Used only here");

const actions = computed(() => [
	{
		label: __("Restore"),
		variant: "solid",
		loading: restoring.value,
		disabled: loading.value,
		onClick: restore,
	},
]);

async function restore(close: () => void) {
	restoring.value = true;
	try {
		await pageStore.restoreSnapshot(props.snapshot as string, changes.value.length ? shared.value : "none");
		close();
	} finally {
		restoring.value = false;
	}
}
</script>
