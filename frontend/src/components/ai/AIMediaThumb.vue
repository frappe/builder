<template>
	<span
		class="relative block shrink-0 overflow-hidden rounded-1 border border-outline-gray-2 bg-surface-gray-2">
		<!-- #t=0.1 makes Safari paint the first frame instead of an empty box -->
		<video
			v-if="media.kind === 'video'"
			:src="`${siteFileURL(media.url)}#t=0.1`"
			class="size-full object-cover"
			muted
			playsinline
			preload="metadata"
			:aria-label="media.name" />
		<img v-else :src="siteFileURL(media.url)" class="size-full object-cover" :alt="media.name" />
		<!-- a paused first frame reads as a photo; the badge says it moves -->
		<span
			v-if="media.kind === 'video'"
			class="absolute bottom-0.5 left-0.5 flex size-4 items-center justify-center rounded-full bg-surface-base text-ink-gray-8"
			aria-hidden="true">
			<span class="lucide-play size-2.5" />
		</span>
	</span>
</template>

<script setup lang="ts">
import { siteFileURL } from "@/utils/frappePage";
import type { UploadedMedia } from "./cardMedia";

/** A small preview of a file the user uploaded through a card: the image, or a
 * muted video's first frame. */
defineProps<{ media: UploadedMedia }>();
</script>
