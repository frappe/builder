<template>
	<!-- the tooltip's trigger is a plain span: frappe-ui's Tooltip and Popover each take their trigger as-child,
	     and a component in between would drop the other's listeners -->
	<Tooltip>
		<span class="inline-flex shrink-0">
			<Popover v-model:open="open" side="top" align="center" :offset="6">
				<template #trigger>
					<!-- frappe-ui's ghost Button, by hand: 28 px square with the ring alone, wider with the count -->
					<button
						type="button"
						class="inline-flex h-7 min-w-7 shrink-0 items-center justify-center gap-1 rounded-4 px-1.5 text-ink-gray-8 transition-colors hover:bg-surface-gray-3 active:bg-surface-gray-4 data-[state=open]:bg-surface-gray-4"
						:aria-label="`${headline}. ${renewalLine()}`">
						<svg viewBox="0 0 16 16" class="size-4 shrink-0 -rotate-90" aria-hidden="true">
							<circle v-bind="CIRCLE" :class="tone === 'out' ? 'stroke-ink-red-4' : 'stroke-ink-gray-2'" />
							<circle
								v-if="arcs.left > 0"
								v-bind="CIRCLE"
								stroke-linecap="round"
								:stroke-dasharray="`${arcs.left} ${arcs.circumference}`"
								:class="arcClass" />
							<circle
								v-if="arcs.held.length > 0"
								v-bind="CIRCLE"
								class="credits-held"
								:class="arcClass"
								:stroke-dasharray="`${arcs.held.length} ${arcs.circumference}`"
								:stroke-dashoffset="-arcs.held.start" />
						</svg>
						<span v-if="tone !== 'ok'" class="text-xs font-semibold tabular-nums" :class="countClass">
							{{ formatCredits(credits.left) }}
						</span>
					</button>
				</template>
				<div class="flex w-[17rem] flex-col p-3 text-p-xs text-ink-gray-7">
					<div class="mb-2 flex items-baseline justify-between gap-2">
						<span
							class="text-base font-semibold tabular-nums"
							:class="tone === 'ok' ? 'text-ink-gray-9' : countClass">
							{{ creditsCount(credits.left) }} left
						</span>
						<span class="shrink-0 text-ink-gray-5">of {{ formatCredits(credits.total) }} today</span>
					</div>
					<!-- used, then what this turn holds (striped); the empty rest is what's left -->
					<div class="flex h-1.5 overflow-hidden rounded-full bg-surface-gray-3" aria-hidden="true">
						<span class="bg-surface-gray-6" :style="{ width: `${meter.used}%` }" />
						<span
							v-if="meter.held > 0"
							class="credits-reserved min-w-[3px]"
							:style="{ width: `${meter.held}%` }" />
					</div>
					<dl class="mt-2.5 flex flex-col gap-1">
						<div v-if="running" class="flex justify-between gap-2">
							<dt class="shrink-0 text-ink-gray-5">This turn</dt>
							<dd class="text-right tabular-nums">{{ turnLine }}</dd>
						</div>
						<div v-if="renewsIn(allowance)" class="flex justify-between gap-2">
							<dt class="shrink-0 text-ink-gray-5">Renews</dt>
							<dd class="text-right">midnight UTC, {{ renewsIn(allowance) }}</dd>
						</div>
					</dl>
					<dl v-if="rates.length" class="mt-2 flex flex-col gap-1 border-t border-outline-elevation-2 pt-2">
						<div v-for="model in rates" :key="model.label" class="flex justify-between gap-2">
							<dt class="truncate text-ink-gray-5">{{ model.label }}</dt>
							<dd class="shrink-0 tabular-nums">{{ formatRate(model.rate) }}</dd>
						</div>
					</dl>
					<p v-if="running" class="mt-2 text-[11px] leading-4 text-ink-gray-5">
						Reserved is the most this step can cost. What it doesn't use comes back.
					</p>
				</div>
			</Popover>
		</span>
		<!-- the popover says all this and more; a tooltip over it would only cover it -->
		<template v-if="!open" #content>
			<span class="flex flex-col">
				<span>{{ headline }}</span>
				<span v-if="allowance" class="opacity-70">{{ renewalLine() }}</span>
			</span>
		</template>
	</Tooltip>
</template>

<script setup lang="ts">
import {
	type SiteAllowance,
	type SiteCredits,
	creditsCount,
	creditsTone,
	formatCredits,
	formatRate,
	meterParts,
	renewsIn,
	ringArcs,
} from "@/components/ai/credits";
import { Popover, Tooltip } from "frappe-ui";
import { computed, ref } from "vue";

/** The site's credits as one ring in the composer: hover for what's left, click for the day, the running
 * turn and each model's rate. */
const props = defineProps<{
	credits: SiteCredits;
	/** a turn of this chat is running: the popover shows what it has used and holds */
	running?: boolean;
	/** when the credits renew */
	allowance: SiteAllowance | null;
	/** the models that spend credits, and what each costs next to Opus 5.5 */
	rates: { label: string; rate: number }[];
}>();

const RADIUS = 6;
const CIRCLE = { cx: 8, cy: 8, r: RADIUS, fill: "none", "stroke-width": 2.5 };

const open = ref(false);
const tone = computed(() => creditsTone(props.credits));
const arcs = computed(() => ringArcs(props.credits, RADIUS));
const meter = computed(() => meterParts(props.credits));
const arcClass = computed(() => (tone.value === "low" ? "stroke-ink-amber-6" : "stroke-ink-gray-7"));
const countClass = computed(() => (tone.value === "out" ? "text-ink-red-6" : "text-ink-amber-7"));

const headline = computed(() =>
	tone.value === "out"
		? "No credits left today"
		: `${formatCredits(props.credits.left)} of ${formatCredits(props.credits.total)} credits left`,
);

const turnLine = computed(() => {
	const { used, held } = props.credits;
	const parts = [
		used > 0 && `${formatCredits(used)} used`,
		held > 0 && `up to ${formatCredits(held)} reserved`,
	];
	return parts.filter(Boolean).join(" · ") || "Nothing yet";
});

// a function, not a computed: the clock moves, and the tooltip reads it afresh each time it opens
const renewalLine = () => `Renews ${renewsIn(props.allowance) || "at midnight UTC"}`;
</script>

<style scoped>
/* what this turn holds, at the ring's end: it may still come back */
.credits-held {
	opacity: 0.35;
	animation: credits-held 1.2s ease-in-out infinite;
}
@keyframes credits-held {
	50% {
		opacity: 0.9;
	}
}
@media (prefers-reduced-motion: reduce) {
	.credits-held {
		animation: none;
		opacity: 0.5;
	}
}
.credits-reserved {
	background: repeating-linear-gradient(135deg, var(--ink-gray-6) 0 2px, transparent 2px 4px);
	opacity: 0.7;
}
</style>
