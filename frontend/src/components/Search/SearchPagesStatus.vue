<template>
	<div v-if="scope === 'all'" class="flex min-h-8 items-center gap-2 px-3 text-xs text-ink-gray-5">
		<template v-if="loading">
			<LoadingIndicator class="size-3" />
			<span class="truncate">
				{{ pageCount ? __("Searching {0} pages…", [pageCount]) : __("Searching other pages…") }}
			</span>
		</template>
		<span v-else-if="error" class="min-w-0 flex-1 truncate text-ink-red-6" :title="error">{{ error }}</span>
		<span v-else class="min-w-0 flex-1 truncate" :class="{ 'text-ink-amber-7': truncated }">
			{{ summary }}
		</span>
		<Button
			v-if="!searchingPages"
			class="ml-auto"
			size="xs"
			variant="ghost"
			:icon="error ? undefined : 'lucide-refresh-cw'"
			:label="error ? __('Retry') : __('Search other pages again')"
			:tooltip="error ? undefined : __('Search other pages again')"
			@click="refresh" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { LoadingIndicator } from "frappe-ui";
import { computed } from "vue";
import { injectSearch } from "./useSearch";

const { scope, query, remote, groups, searchingPages } = injectSearch();
const { loading, error, truncated, filtered, pageCount, refresh } = remote;

// the server sends the pages holding the term anywhere in their JSON, keys included
const pagesWithMatches = computed(() => groups.value.filter((group) => group.source.kind === "page").length);

const summary = computed(() => {
	const pages = pageCount.value;
	if (truncated.value) return __("Only the {0} most recently edited pages were searched", [pages]);
	const matched = pagesWithMatches.value;
	if (filtered.value && matched > 1) return __("{0} other pages have matches", [matched]);
	if (filtered.value && matched === 1) return __("1 other page has matches");
	if (filtered.value) return __("No other page contains this");
	if (pages > 1) return __("{0} other pages searched", [pages]);
	if (pages === 1) return __("1 other page searched");
	return query.value.isEmpty ? __("No other pages") : __("No other page contains this");
});
</script>
