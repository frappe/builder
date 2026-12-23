<template>
	<div class="w-full">
		<div v-if="label || mode === 'multi'" class="mb-1.5 flex items-baseline justify-between gap-2">
			<p v-if="label" :id="labelId" class="text-xs font-medium text-ink-gray-6">{{ label }}</p>
			<!-- multi tiles otherwise look like single ones: say several can be picked -->
			<p v-if="mode === 'multi'" class="shrink-0 text-xs text-ink-gray-4" aria-live="polite">
				{{ multiHint(selected?.size || 0) }}
			</p>
		</div>
		<div
			class="flex w-full flex-wrap gap-2"
			:role="mode === 'tap' ? undefined : 'group'"
			:aria-labelledby="label ? labelId : undefined">
			<button
				v-for="(option, j) in options"
				:key="j"
				type="button"
				:role="mode === 'multi' ? 'checkbox' : undefined"
				:aria-checked="mode === 'multi' ? isPicked(j) : undefined"
				:aria-pressed="mode === 'pick' ? isPicked(j) : undefined"
				:disabled="disabled"
				class="flex flex-1 basis-48 flex-col items-start gap-2 rounded-6 border bg-surface-base px-3 py-2.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3 disabled:cursor-not-allowed disabled:opacity-50"
				:class="
					isPicked(j)
						? 'border-outline-gray-9 ring-1 ring-outline-gray-9'
						: 'border-outline-gray-2 hover:border-outline-gray-3 hover:bg-surface-gray-2'
				"
				@click="emit('pick', j)">
				<!-- a direction's mockup, screenshotted: its first screen, whole width -->
				<img
					v-if="option.screenshot && safeSrc(option.screenshot)"
					:src="siteFileURL(option.screenshot)"
					class="aspect-[16/10] w-full rounded-4 border border-black/10 object-cover object-top"
					loading="lazy"
					alt="" />
				<!-- photo option (search_images thumb): the picture IS the choice -->
				<img
					v-else-if="option.image && safeSrc(option.image)"
					:src="siteFileURL(option.image)"
					class="h-24 w-full rounded-4 border border-black/10 object-cover"
					loading="lazy"
					alt="" />
				<span
					v-else-if="option.colors?.length"
					class="flex shrink-0 overflow-hidden rounded-4 border border-black/10">
					<span
						v-for="color in option.colors.slice(0, 5)"
						:key="color"
						class="size-3.5"
						:style="{ backgroundColor: color }" />
				</span>
				<span class="flex w-full items-start gap-2">
					<!-- A tap that records rather than sends needs to show it took: a box
					     for pick-several, a dot for pick-one. -->
					<span
						v-if="mode !== 'tap'"
						class="mt-px flex size-4 shrink-0 items-center justify-center border transition-colors"
						:class="indicatorClass(j)"
						aria-hidden="true">
						<span v-if="mode === 'multi' && isPicked(j)" class="lucide-check size-3" />
					</span>
					<span class="flex min-w-0 flex-1 flex-col gap-1">
						<span class="text-p-sm font-medium leading-snug text-ink-gray-8">{{ option.label }}</span>
						<span v-if="option.description" class="line-clamp-3 text-p-xs leading-snug text-ink-gray-5">
							{{ option.description }}
						</span>
					</span>
				</span>
			</button>
		</div>
	</div>
</template>

<script setup lang="ts">
import { siteFileURL } from "@/utils/frappePage";
import { useId } from "vue";
import type { UIElement } from "./cardAnswers";
import { multiHint, type ChoiceMode } from "./cardForm";
import { safeSrc } from "./cardMedia";

/** A `choices` atom's option tiles. How a tap lands (sends, records one, or
 * toggles one of several) is the card's call; the tiles show which it is. */

const props = defineProps<{
	options: UIElement[];
	mode: ChoiceMode;
	selected?: Set<number>;
	label?: string;
	disabled?: boolean;
}>();

const emit = defineEmits<{ pick: [index: number] }>();

const labelId = useId();

function isPicked(j: number): boolean {
	return props.mode !== "tap" && !!props.selected?.has(j);
}

function indicatorClass(j: number): string {
	const shape = props.mode === "multi" ? "rounded-1" : "rounded-full";
	if (!isPicked(j)) return `${shape} border-outline-gray-4 bg-surface-base`;
	// a filled box, or a thick ring around a surface-base dot, as frappe-ui's own controls
	return props.mode === "multi"
		? `${shape} border-transparent bg-surface-gray-10 text-ink-base`
		: `${shape} border-[5px] border-outline-gray-9 bg-surface-base`;
}
</script>
