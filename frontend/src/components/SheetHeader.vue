<template>
	<!-- the look of Bob's panel header. Sticky: the sheet scrolls its whole body, and a selection or a focused field scrolls it on open -->
	<div
		class="sticky top-0 z-10 mb-3 flex h-14 shrink-0 items-center gap-1 border-b border-outline-gray-1 bg-surface-base px-3">
		<slot name="prefix" />
		<!-- one step above a panel's section labels, and one below a phone page's title -->
		<div class="min-w-0 flex-1 truncate text-lg font-semibold text-ink-gray-9">{{ title }}</div>
		<slot name="suffix" />
	</div>
</template>
<script setup lang="ts">
defineProps<{ title?: string }>();
</script>
