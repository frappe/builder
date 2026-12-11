<template>
	<div class="flex flex-col gap-1">
		<OnboardingChoice
			v-if="canClone && serviceLive"
			:title="__('Bring your website')"
			:description="__('Copy pages, text and images from your website.')"
			@click="emit('choose', 'clone')">
			<template #icon><LucideGlobe class="size-4" /></template>
		</OnboardingChoice>
		<OnboardingChoice
			:title="__('Use a template')"
			:description="__('Pick a design and make it yours.')"
			@click="emit('choose', 'template')">
			<template #icon><LucideLayoutTemplate class="size-4" /></template>
		</OnboardingChoice>
		<OnboardingChoice
			:title="__('Start blank')"
			:description="__('An empty page and a free hand.')"
			@click="emit('choose', 'blank')">
			<template #icon><LucideFilePlus class="size-4" /></template>
		</OnboardingChoice>
	</div>
</template>

<script setup lang="ts">
import type { AIStartOffer } from "@/composables/useAIStart";
import { __ } from "@/translation";
import { useTimeoutPoll } from "@vueuse/core";
import { call } from "frappe-ui";
import { ref, watch } from "vue";
import LucideFilePlus from "~icons/lucide/file-plus";
import LucideGlobe from "~icons/lucide/globe";
import LucideLayoutTemplate from "~icons/lucide/layout-template";
import OnboardingChoice from "./OnboardingChoice.vue";

// aiStart is still passed by the survey; the describe option it drove is gone
const props = defineProps<{ canClone: boolean; aiStart: AIStartOffer }>();
const emit = defineEmits<{ choose: [path: "describe" | "clone" | "template" | "blank"] }>();

const serviceLive = ref(false);
const { resume, pause } = useTimeoutPoll(
	async () => {
		serviceLive.value =
			(await call<boolean>("builder.clone_onboarding.clone_available").catch(() => false)) === true;
	},
	30_000,
	{ immediate: false, immediateCallback: true },
);
watch(
	() => props.canClone,
	(eligible) => {
		serviceLive.value = false;
		if (eligible) resume();
		else pause();
	},
	{ immediate: true },
);
</script>
