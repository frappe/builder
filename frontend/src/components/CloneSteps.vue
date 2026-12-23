<template>
	<ol v-if="steps.length" class="m-0 flex list-none flex-col gap-2.5 p-0">
		<li v-for="(text, index) in steps" :key="index" class="flex items-start gap-2.5 text-p-sm">
			<LoadingIndicator v-if="running && isLast(index)" class="mt-0.5 size-4 shrink-0 text-ink-gray-6" />
			<LucideX v-else-if="failed && isLast(index)" class="mt-0.5 size-4 shrink-0 text-ink-red-6" />
			<LucideCheck v-else class="mt-0.5 size-4 shrink-0 text-ink-gray-4" />
			<span :class="isLast(index) && !done ? 'text-ink-gray-8' : 'text-ink-gray-5'">{{ text }}</span>
		</li>
	</ol>
</template>

<script setup lang="ts">
// A clone's latest steps, oldest first, the one under way with a spinner: in onboarding and in the dashboard's
// progress dialog, both following the one clone useSiteClone polls.
import { useSiteClone } from "@/composables/useSiteClone";
import { __ } from "@/translation";
import { LoadingIndicator } from "frappe-ui";
import { computed } from "vue";
import LucideCheck from "~icons/lucide/check";
import LucideX from "~icons/lucide/x";

const props = defineProps<{ limit: number }>();
const { progress, done, failed, running } = useSiteClone();
const steps = computed(() => {
	const latest = progress.value.slice(-props.limit);
	// the service logs its first step a few seconds after the start
	return latest.length || !running.value ? latest : [__("Starting…")];
});
const isLast = (index: number) => index === steps.value.length - 1;
</script>
