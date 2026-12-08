<template>
	<div class="sticky top-0 z-[1] flex items-center gap-1.5 bg-surface-base px-3 pb-1 pt-3 text-sm">
		<span :class="[icon, 'size-3.5 shrink-0 text-ink-gray-5']" aria-hidden="true" />
		<span class="shrink-0 truncate font-medium text-ink-gray-8">{{ group.source.title }}</span>
		<span class="min-w-0 flex-1 truncate text-ink-gray-5">{{ subtitle }}</span>
		<span class="shrink-0 text-xs text-ink-gray-5">{{ group.count }}</span>
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { computed } from "vue";
import type { SearchedSource } from "./searchGroups";
import { injectSearch } from "./useSearch";

const props = defineProps<{ group: SearchedSource & { count: number } }>();

const { live } = injectSearch();

const isComponent = computed(
	() => props.group.source.kind === "component" || (props.group.source.isLive && live.isFragment()),
);
const icon = computed(() => (isComponent.value ? "lucide-box" : "lucide-file"));

const subtitle = computed(() => {
	const { source } = props.group;
	if (source.isLive) return live.isFragment() ? __("This component") : __("This page");
	if (source.kind === "component") return __("Find only");
	return source.route ? `/${source.route.replace(/^\//, "")}` : "";
});
</script>
