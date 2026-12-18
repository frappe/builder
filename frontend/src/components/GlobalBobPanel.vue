<template>
	<!-- mounted on first open and then only moved or hidden, so a running turn goes on -->
	<div v-if="hasOpened" v-show="false">
		<Teleport defer :to="slot || 'body'" :disabled="!slot">
			<BuilderAIChatPanel :isOpen="isOpen">
				<template v-if="!isInEditor" #actions>
					<Button variant="ghost" icon="lucide-x" :tooltip="__('Close')" @click="toggle" />
				</template>
			</BuilderAIChatPanel>
		</Teleport>
	</div>
</template>
<script setup lang="ts">
import { useBobPanel } from "@/components/ai/bobPanel";
import { __ } from "@/translation";
import { useKeyboardShortcut } from "frappe-ui";
import { defineAsyncComponent, ref, watchEffect } from "vue";

// the panel brings its own markdown, yaml and sanitiser stack, so it waits to be opened
const BuilderAIChatPanel = defineAsyncComponent(() => import("@/components/BuilderAIChatPanel.vue"));

const { isInEditor, isOpen, slot, toggle } = useBobPanel();
const hasOpened = ref(false);
watchEffect(() => isOpen.value && (hasOpened.value = true));

useKeyboardShortcut({
	combo: "Mod+Shift+O",
	description: __("Show Bob AI"),
	group: __("View"),
	handler: toggle,
});
</script>
