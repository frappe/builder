<template>
	<!-- The whole zone takes a dropped file. Handled here and stopped, a drop is
	     this card's answer, never an attachment for the chat message. -->
	<div
		class="relative w-full rounded-6 border transition-colors"
		:class="zoneClass"
		@dragenter="onDragEnter"
		@dragover="onDragOver"
		@dragleave="onDragLeave"
		@drop="onDrop">
		<input
			ref="picker"
			type="file"
			:accept="ACCEPTED_TYPES"
			class="hidden"
			tabindex="-1"
			@change="onPicked" />

		<div v-if="uploading" class="flex items-center gap-3 px-3 py-2.5">
			<div class="min-w-0 flex-1">
				<p class="truncate text-p-sm text-ink-gray-7">{{ progressLabel }}</p>
				<div
					class="mt-1.5 h-1 overflow-hidden rounded-full bg-surface-gray-3"
					role="progressbar"
					aria-valuemin="0"
					aria-valuemax="100"
					:aria-valuenow="state.progress"
					:aria-label="progressLabel">
					<div
						class="h-full rounded-full bg-surface-gray-7 transition-[width] duration-200"
						:style="{ width: `${state.progress}%` }" />
				</div>
			</div>
			<!-- the way out of an upload that stalls: nothing else ends it -->
			<Button size="sm" variant="ghost" @click="cancel">Cancel</Button>
		</div>

		<div v-else-if="modelValue" class="flex items-center gap-3 p-2">
			<AIMediaThumb :media="modelValue" class="h-12 w-16" />
			<div class="min-w-0 flex-1">
				<p class="truncate text-p-sm font-medium text-ink-gray-8">{{ modelValue.name }}</p>
				<p class="text-p-xs text-ink-gray-5">
					{{ modelValue.kind === "video" ? "Video" : "Image" }} uploaded
				</p>
			</div>
			<Button size="sm" variant="subtle" :disabled="disabled" @click="openPicker">Replace</Button>
		</div>

		<button
			v-else
			type="button"
			class="flex w-full flex-col items-center gap-1 rounded-6 px-3 py-4 text-center focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3 disabled:cursor-not-allowed"
			:disabled="disabled"
			:aria-label="label ? `${label}: choose or drop an image or video` : undefined"
			@click="openPicker">
			<span class="lucide-image-up size-4 text-ink-gray-5" aria-hidden="true" />
			<span class="text-p-sm font-medium text-ink-gray-7">Drop an image or video, or choose a file</span>
			<span class="text-p-xs text-ink-gray-4">Up to {{ MAX_UPLOAD_MB }} MB</span>
		</button>

		<div
			v-if="error && !uploading"
			class="flex items-center gap-2 border-t border-dashed border-outline-gray-2 px-3 py-2"
			role="alert">
			<span class="lucide-circle-alert size-3.5 shrink-0 text-ink-red-7" aria-hidden="true" />
			<p class="min-w-0 flex-1 text-p-xs text-ink-red-7">{{ error }}</p>
			<Button v-if="canRetry" size="sm" variant="subtle" :disabled="disabled" @click="retry">
				Try again
			</Button>
		</div>

		<div
			v-if="dragging"
			class="pointer-events-none absolute inset-0 flex items-center justify-center rounded-6 bg-surface-blue-1 text-p-sm font-medium text-ink-blue-7">
			Drop to upload
		</div>
	</div>
</template>

<script setup lang="ts">
import { Button, useFileUpload } from "frappe-ui";
import { computed, onBeforeUnmount, ref } from "vue";
import AIMediaThumb from "./AIMediaThumb.vue";
import { ACCEPTED_TYPES, MAX_UPLOAD_BYTES, pickDropped, type UploadedMedia } from "./cardMedia";
import { CardUpload } from "./cardUpload";

/** The `upload` atom: one image or video of the user's own, dropped on the zone
 * or picked, sent PUBLIC so the page can show it. */

const props = defineProps<{
	modelValue?: UploadedMedia | null;
	label?: string;
	/** The card isn't live: no picking, no dropping. */
	disabled?: boolean;
}>();

const emit = defineEmits<{
	"update:modelValue": [media: UploadedMedia | null];
	/** While a file is on its way, so the card holds its submit until it lands. */
	busy: [uploading: boolean];
}>();

const MAX_UPLOAD_MB = MAX_UPLOAD_BYTES / 1024 / 1024;

const { upload, state } = useFileUpload();
const card = new CardUpload(upload, {
	onStart: () => {
		emit("update:modelValue", null);
		emit("busy", true);
	},
	onDone: (media) => emit("update:modelValue", media),
	onSettle: () => emit("busy", false),
});
const { uploading, error, canRetry } = card;
const picker = ref<HTMLInputElement | null>(null);
const dragging = ref(false);
let dragDepth = 0;

const progressLabel = computed(() => {
	const name = card.file.value?.name || "file";
	return state.progress >= 100 ? `Saving ${name}…` : `Uploading ${name} · ${state.progress}%`;
});

const zoneClass = computed(() => {
	if (dragging.value) return "border-dashed border-outline-blue-3";
	if (props.disabled) return "border-dashed border-outline-gray-2 opacity-60";
	if (error.value && !uploading.value && !props.modelValue) return "border-dashed border-outline-red-3";
	if (uploading.value || props.modelValue) return "border-outline-gray-2";
	return "border-dashed border-outline-gray-3 hover:border-outline-gray-4 hover:bg-surface-gray-2";
});

function start(file: File | undefined) {
	if (file && !props.disabled) card.start(file);
}

function retry() {
	if (!props.disabled) card.retry();
}

function cancel() {
	card.cancel();
}

function openPicker() {
	if (!props.disabled) picker.value?.click();
}

function onPicked(event: Event) {
	const input = event.target as HTMLInputElement;
	const file = input.files?.[0];
	// cleared, so picking the same file again after a failure still fires change
	input.value = "";
	start(file);
}

// --- drag and drop ---------------------------------------------------------
// Only a drag that carries files, onto a live card that isn't mid-upload, is
// taken. Anything else (a block dragged from the canvas, text) passes through.

function takesDrag(event: DragEvent): boolean {
	const types = Array.from(event.dataTransfer?.types || []);
	return !props.disabled && !uploading.value && types.includes("Files");
}

function onDragEnter(event: DragEvent) {
	if (!takesDrag(event)) return;
	event.preventDefault();
	event.stopPropagation();
	// enter and leave fire for every child crossed; count them so the hover holds
	dragDepth += 1;
	dragging.value = true;
}

function onDragOver(event: DragEvent) {
	if (!takesDrag(event)) return;
	event.preventDefault();
	event.stopPropagation();
	if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
}

function onDragLeave(event: DragEvent) {
	if (!dragging.value) return;
	event.stopPropagation();
	dragDepth = Math.max(0, dragDepth - 1);
	if (!dragDepth) dragging.value = false;
}

function onDrop(event: DragEvent) {
	dragDepth = 0;
	dragging.value = false;
	if (!takesDrag(event)) return;
	event.preventDefault();
	event.stopPropagation();
	start(pickDropped(Array.from(event.dataTransfer?.files || [])));
}

// The card holds its steps still while a file is on its way, so this is the
// card going away: stop sending, and release its submit.
onBeforeUnmount(() => card.cancel());
</script>
