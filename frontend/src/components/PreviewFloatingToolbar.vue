<template>
	<div
		ref="toolbar"
		:style="pinned ? undefined : style"
		class="fixed z-20 flex select-none items-center gap-1 rounded-6 border border-outline-gray-2 bg-surface-base p-1 shadow-xl"
		:class="
			pinned
				? 'no-scrollbar bottom-[calc(1rem+env(safe-area-inset-bottom))] left-1/2 max-w-[calc(100vw-1rem)] -translate-x-1/2 touch-pan-x overflow-x-auto'
				: 'touch-none'
		">
		<span
			v-if="!pinned"
			ref="dragHandle"
			class="lucide-grip-vertical size-4 shrink-0 text-ink-gray-4 hover:text-ink-gray-7"
			:class="isDragging ? 'cursor-grabbing' : 'cursor-grab'"
			aria-hidden="true" />
		<Button
			v-for="action in actions"
			:key="action.label"
			:variant="action.active ? 'subtle' : 'ghost'"
			size="sm"
			:icon="action.icon"
			:label="action.label"
			:tooltip="action.label"
			@click="action.onClick" />
		<PublishButton size="sm" iconOnly />
	</div>
</template>
<script lang="ts" setup>
import PublishButton from "@/components/PublishButton.vue";
import {
	Position,
	StorageSerializers,
	clamp,
	useDraggable,
	useEventListener,
	useStorage,
} from "@vueuse/core";
import { Button } from "frappe-ui";
import { type Component, onMounted, ref, toRef, watch } from "vue";

const props = defineProps<{
	container: HTMLElement | null;
	actions: { icon: string | Component; label: string; onClick: () => void; active?: boolean }[];
	// stays at the bottom center, without the drag handle
	pinned?: boolean;
}>();

const toolbar = ref<HTMLElement | null>(null);
const dragHandle = ref<HTMLElement | null>(null);
const savedPosition = useStorage<Position | null>("previewFloatingToolbarPosition", null, localStorage, {
	serializer: StorageSerializers.object,
});

const { x, y, style, isDragging } = useDraggable(toolbar, {
	handle: dragHandle,
	disabled: toRef(() => props.pinned),
	containerElement: () => props.container,
	initialValue: savedPosition.value || { x: 0, y: 0 },
	// without pointer capture, the iframe swallows the move events
	onStart: (_, event) => {
		dragHandle.value?.setPointerCapture(event.pointerId);
	},
	onEnd: (position) => (savedPosition.value = { ...position }),
});

const placeInsideContainer = () => {
	const bounds = props.container?.getBoundingClientRect();
	const size = toolbar.value?.getBoundingClientRect();
	if (!bounds || !size) return;
	const margin = 12;
	const topOffset = 32;
	const target = savedPosition.value || {
		x: bounds.left + (bounds.width - size.width) / 2,
		y: bounds.top + topOffset,
	};
	x.value = clamp(target.x, bounds.left + margin, bounds.right - size.width - margin);
	y.value = clamp(target.y, bounds.top + margin, bounds.bottom - size.height - margin);
};

watch(() => props.container, placeInsideContainer, { flush: "post" });
onMounted(placeInsideContainer);
useEventListener(window, "resize", placeInsideContainer);
</script>
