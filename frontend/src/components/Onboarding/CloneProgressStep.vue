<template>
	<div class="flex flex-col gap-5">
		<CloneSteps :limit="5" />
		<Button
			v-if="done"
			variant="solid"
			size="md"
			class="w-full"
			:label="__('Open your pages')"
			@click="emit('open')" />
		<Button
			v-else-if="failed"
			variant="solid"
			size="md"
			class="w-full"
			:label="__('Try again')"
			@click="emit('retry')" />
		<Button
			v-else
			variant="subtle"
			size="md"
			class="w-full"
			:label="__('Look around meanwhile')"
			@click="emit('open')" />
	</div>
</template>

<script setup lang="ts">
import CloneSteps from "@/components/CloneSteps.vue";
import { useSiteClone } from "@/composables/useSiteClone";
import { __ } from "@/translation";
import { Button } from "frappe-ui";

const emit = defineEmits<{ open: []; retry: [] }>();
const { done, failed } = useSiteClone();
</script>
