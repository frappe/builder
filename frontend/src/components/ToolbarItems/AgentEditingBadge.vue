<template>
	<div class="flex items-center gap-2">
		<Tooltip
			:text="
				__(
					'An AI agent is changing this page through the connector. Editing comes back when it publishes, or a minute and a half after its last change.',
				)
			"
			:hoverDelay="300"
			:offset="12">
			<Badge variant="subtle" theme="blue">
				<template #prefix><span class="size-1.5 animate-pulse rounded-full bg-current" /></template>
				{{ __("Agent editing") }}
			</Badge>
		</Tooltip>
		<!-- the hold is only the editor's: the agent goes on, and its next change holds the page again -->
		<Button size="sm" variant="subtle" @click="builderStore.agentEditing = false">
			{{ __("Edit anyway") }}
		</Button>
	</div>
</template>
<script setup lang="ts">
import useBuilderStore from "@/stores/builderStore";
import { __ } from "@/translation";
import { Badge, Tooltip } from "frappe-ui";

const builderStore = useBuilderStore();
</script>
