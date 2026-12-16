<template>
	<!-- a phone has no side panels, so it edits the selection from here -->
	<div
		v-if="builderStore.isSmallScreen"
		class="pointer-events-auto absolute -right-1 -top-11 flex gap-0.5 rounded-6 border border-outline-gray-2 bg-surface-base p-0.5 shadow-md"
		@pointerdown.stop
		@mousedown.stop
		@click.stop>
		<AdaptiveDropdown :options="addOptions" :title="__('Add')">
			<Button variant="ghost" icon="lucide-plus" :aria-label="__('Add')" />
		</AdaptiveDropdown>
		<Button
			variant="ghost"
			icon="lucide-pencil"
			:aria-label="__('Edit Properties')"
			@click="builderStore.showBlockProperties = true" />
	</div>
</template>
<script setup lang="ts">
import type Block from "@/block";
import AdaptiveDropdown from "@/components/Controls/AdaptiveDropdown.vue";
import useBuilderStore from "@/stores/builderStore";
import { __ } from "@/translation";
import getBlockTemplate from "@/utils/blockTemplate";
import { Button } from "frappe-ui";

const props = defineProps<{ block: Block }>();
const builderStore = useBuilderStore();

// the editor's draw tools, which a finger cannot drag out
const addBlock = (type: "container" | "text" | "image") => {
	const template = getBlockTemplate(type);
	// a drawn container gets its size from the drag
	if (type === "container") Object.assign(template.baseStyles!, { width: "100%", height: "100px" });
	if (props.block.canHaveChildren()) return props.block.addChild(template);
	props.block.getParentBlock()?.addChildAfter(template, props.block);
};

const addOptions = [
	{ label: __("Container"), icon: "lucide-square", onClick: () => addBlock("container") },
	{ label: __("Text"), icon: "lucide-type", onClick: () => addBlock("text") },
	{ label: __("Image"), icon: "lucide-image", onClick: () => addBlock("image") },
];
</script>
