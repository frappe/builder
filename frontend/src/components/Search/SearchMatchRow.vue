<template>
	<div
		ref="element"
		class="flex min-h-6 cursor-pointer items-center gap-1 rounded-4 py-0.5 pl-8 pr-1 text-sm hover:bg-surface-gray-2"
		:class="{ '!bg-surface-gray-3': isCurrent, 'opacity-50': excluded }"
		:title="field.value"
		@mouseenter="hoveredKey = row.key"
		@mouseleave="hoveredKey === row.key && (hoveredKey = null)"
		@click="open(row)">
		<!-- the context gives way first, then the old value, so the replacement is the last thing cut;
		 the parts clip without nowrap, which would drop the spaces at their edges -->
		<div class="flex min-w-0 flex-1 items-center overflow-hidden whitespace-pre text-ink-gray-7">
			<span v-if="field.label" class="mr-1.5 max-w-[40%] shrink-0 truncate text-ink-gray-5">
				{{ field.label }}
			</span>
			<!-- right-to-left so the ellipsis falls at the far end, keeping the text next to the hit -->
			<span
				v-if="parts.before && !hitToken"
				class="min-w-0 shrink-[1000] overflow-hidden text-ellipsis [direction:rtl]">
				<bdi dir="ltr">{{ before }}</bdi>
			</span>
			<span class="flex min-w-0 shrink items-center">
				<template v-if="replacementText !== null">
					<del
						v-if="!inserts"
						class="min-w-0 shrink-[10] overflow-hidden text-ellipsis rounded-2 bg-surface-red-2 text-ink-red-7">
						<TokenPill v-if="hitToken" :token="hitToken" />
						<template v-else>{{ parts.hit }}</template>
					</del>
					<TokenPill v-if="replace.token" :token="replace.token" class="ml-0.5" />
					<ins
						v-else
						class="min-w-0 overflow-hidden text-ellipsis rounded-2 bg-surface-green-2 text-ink-green-7 no-underline">
						{{ replacementText }}
					</ins>
				</template>
				<span
					v-else-if="inserts"
					class="mx-px h-3.5 w-0.5 shrink-0 rounded-full bg-surface-amber-6"
					:aria-label="__('Insertion point')" />
				<mark
					v-else
					class="min-w-0 overflow-hidden text-ellipsis rounded-2 bg-surface-amber-2 text-ink-gray-9">
					<TokenPill v-if="hitToken" :token="hitToken" />
					<template v-else>{{ parts.hit }}</template>
				</mark>
			</span>
			<span v-if="parts.after" class="min-w-0 shrink-[1000] overflow-hidden text-ellipsis">
				{{ parts.after }}
			</span>
		</div>
		<Tooltip v-if="field.inherited" :text="__('Inherited from the component')">
			<span class="lucide-box size-3 shrink-0 text-ink-violet-6" aria-hidden="true" />
		</Tooltip>
		<Tooltip v-if="field.readOnlyReason" :text="field.readOnlyReason">
			<span class="lucide-lock size-3 shrink-0 text-ink-gray-4" aria-hidden="true" />
		</Tooltip>
		<!-- mounted for the hovered row only: hundreds of rows each holding buttons slow typing -->
		<div
			v-if="replaceOpen && hoveredKey === row.key && !field.readOnlyReason"
			class="flex shrink-0 items-center">
			<Button
				v-if="!excluded && preview(row) !== null"
				variant="ghost"
				size="xs"
				icon="lucide-replace"
				:label="deletes ? __('Delete') : __('Replace')"
				:tooltip="deletes ? __('Delete') : __('Replace')"
				@click.stop="replaceOnly([row.key])" />
			<Button
				variant="ghost"
				size="xs"
				:icon="excluded ? 'lucide-plus' : 'lucide-x'"
				:label="excluded ? __('Include') : __('Exclude')"
				:tooltip="excluded ? __('Include') : __('Exclude')"
				@click.stop="toggleExcluded([row.key])" />
		</div>
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { snippet } from "@/utils/search";
import { Tooltip } from "frappe-ui";
import { computed, nextTick, ref, watch } from "vue";
import type { MatchRow } from "./searchGroups";
import TokenPill from "./TokenPill.vue";
import { injectSearch } from "./useSearch";

const props = defineProps<{ row: MatchRow }>();

const {
	replace,
	replaceOpen,
	deletes,
	hoveredKey,
	currentKey,
	isExcluded,
	preview,
	open,
	replaceOnly,
	toggleExcluded,
} = injectSearch();

const element = ref<HTMLElement | null>(null);

const field = computed(() => props.row.match.field);
const parts = computed(() => snippet(field.value.value, props.row.occurrence));
// the right-to-left span drops a space at its end, the one right before the hit
const before = computed(() => parts.value.before.replace(/ $/, "\u00a0"));
// an empty match (a regex like ^) is a place to insert at, not text
const inserts = computed(() => props.row.occurrence.start === props.row.occurrence.end);
const excluded = computed(() => isExcluded(props.row.key));
const isCurrent = computed(() => currentKey.value === props.row.key);
// a token hit reads better as the token's name than as var(--<id>)
const hitToken = computed(() => {
	const { input } = props.row.results.query;
	return typeof input === "string" ? null : input.token;
});
// the live preview of what Replace turns the hit into; an empty replacement keeps the plain highlight
const replacementText = computed(() =>
	replaceOpen.value && !excluded.value && !deletes.value ? preview(props.row) : null,
);

watch(
	isCurrent,
	(current) => {
		if (current) nextTick(() => element.value?.scrollIntoView({ block: "nearest" }));
	},
	{ immediate: true },
);
</script>
