<template>
	<Dialog
		v-model="open"
		size="lg"
		:title="__('Restore version')"
		:message="__('This loads the version into your draft. Your live page changes only when you publish.')"
		:actions="actions">
		<div v-if="loading" class="flex justify-center py-6">
			<LoadingIndicator class="size-4 text-ink-gray-5" />
		</div>
		<div v-else-if="changes.length" class="flex flex-col gap-5">
			<div class="flex flex-col gap-1">
				<p class="text-p-sm text-ink-gray-5">{{ __("Changed since this version") }}</p>
				<div
					v-for="change in changes"
					:key="`${change.type}-${change.name}`"
					class="flex items-center gap-3 py-1.5">
					<div class="flex size-7 shrink-0 items-center justify-center rounded-4 bg-surface-gray-2">
						<span
							v-if="getColor(change.version)"
							class="size-4 rounded-full border border-outline-gray-2"
							:style="{ background: getColor(change.version) }" />
						<span v-else class="size-4 text-ink-gray-6" :class="CHANGE_ICONS[change.type]" />
					</div>
					<div class="min-w-0 flex-1 leading-tight">
						<div class="truncate text-base text-ink-gray-9">{{ change.label }}</div>
						<div class="truncate text-p-sm text-ink-gray-5">{{ getChangeSummary(change) }}</div>
					</div>
					<span class="shrink-0 text-p-sm text-ink-gray-5">{{ getPagesLabel(change) }}</span>
				</div>
			</div>
			<RadioGroup v-model="shared" :label="__('Restore shared items for')">
				<Radio
					value="this_page"
					:label="__('This page')"
					:description="
						__('This page uses copies of the changed items. Other pages keep the current ones.')
					" />
				<Radio
					value="all_pages"
					:label="__('All pages')"
					:description="__('Every page that uses these items changes, live pages too.')" />
			</RadioGroup>
		</div>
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
const shared = ref<SharedRestore>("this_page");

const CHANGE_TYPES: Record<RestoreChange["type"], string> = {
	token: __("Token"),
	script: __("Script"),
};
const CHANGE_ICONS: Record<RestoreChange["type"], string> = {
	token: "lucide-droplet",
	script: "lucide-code",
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

// a token's state is its fields; only a color token has a color to show
const getColor = (state: unknown) => {
	const token = state as { type?: string; value?: string } | null;
	return token?.type === "Color" ? token.value : undefined;
};

function getChangeSummary(change: RestoreChange) {
	const type = CHANGE_TYPES[change.type];
	if (change.live === null) return __("{0} · deleted since this version", [type]);
	const version = getColor(change.version);
	const live = getColor(change.live);
	if (version && live) return __("{0} · {1}, now {2}", [type, version, live]);
	return __("{0} · changed since this version", [type]);
}

const getPagesLabel = (change: RestoreChange) => {
	if (!change.other_pages) return __("Only this page");
	return change.other_pages === 1 ? __("1 other page") : __("{0} other pages", [change.other_pages]);
};

const actions = computed(() => [
	{ label: __("Cancel") },
	{
		label: __("Restore"),
		variant: "solid",
		disabled: loading.value,
		onClick: async ({ close }: { close: () => void }) => {
			await pageStore.restoreSnapshot(props.snapshot as string, changes.value.length ? shared.value : "none");
			close();
		},
	},
]);
</script>
