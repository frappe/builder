<template>
	<!-- a phone's top bar, with the same look as the floating toolbar below -->
	<div
		class="fixed left-3 top-[calc(0.75rem+env(safe-area-inset-top))] z-20 flex gap-1 rounded-6 border border-outline-gray-2 bg-surface-base p-1 shadow-xl">
		<Button variant="ghost" icon="lucide-arrow-left" :aria-label="__('Back')" @click="emit('back')" />
		<Button
			variant="ghost"
			icon="lucide-settings"
			:aria-label="__('Settings')"
			@click="isSettingsOpen = true" />
	</div>
	<SettingsSheet v-model:open="isSettingsOpen" />
</template>
<script setup lang="ts">
import SettingsSheet from "@/components/SettingsSheet.vue";
import { __ } from "@/translation";
import { Button } from "frappe-ui";
import { ref } from "vue";

const emit = defineEmits<{ back: [] }>();
const isSettingsOpen = ref(false);
</script>
