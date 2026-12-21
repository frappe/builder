<template>
	<!-- in each screen's header, just left of its primary button -->
	<Tooltip :text="__('Bob AI')" :hoverDelay="600" :offset="12">
		<Button :variant="isOpen ? 'subtle' : 'ghost'" icon="lucide-sparkle" @click="toggle" />
	</Tooltip>
</template>
<script setup lang="ts">
import { useBobPanel } from "@/components/ai/bobPanel";
import { __ } from "@/translation";
import { Tooltip } from "frappe-ui";

const { isOpen, toggle } = useBobPanel();
</script>
