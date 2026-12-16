<template>
	<!-- a phone has no room to drag a popup around -->
	<BottomSheet
		v-if="builderStore.isSmallScreen"
		:open="modelValue"
		@update:open="(open: boolean) => emit('update:modelValue', open)">
		<div class="flex items-center justify-between px-4 pb-2 text-ink-gray-9">
			<slot name="header"></slot>
			<Button
				v-if="actionLabel && actionHandler"
				@click="actionHandler"
				:label="actionLabel"
				variant="solid" />
		</div>
		<div class="px-4 pb-6">
			<slot name="content"></slot>
		</div>
	</BottomSheet>
	<teleport v-else to="#popovers">
		<div class="relative" ref="popover">
			<div class="fixed" @mousedown.stop>
				<div
					ref="popoverContent"
					class="fixed flex flex-col gap-1 overflow-hidden rounded-6 border border-outline-gray-2 bg-surface-base shadow-2xl"
					:class="{ 'transition-all duration-300 ease-in-out': isTransitioning }"
					:style="{
						width: width + 'px',
						minHeight: height + 'px',
						left: popupLeft + 'px',
						top: popupTop + 'px',
					}">
					<div
						ref="headerRef"
						class="flex cursor-grab select-none items-center justify-between px-4 py-2 pr-3 text-sm text-ink-gray-9"
						:class="{ 'cursor-grabbing': isDragging }"
						@mousedown="startDrag">
						<slot name="header"></slot>
						<div class="flex items-center gap-2">
							<Button
								v-if="actionLabel && actionHandler"
								@click="actionHandler"
								:label="actionLabel"
								variant="solid"></Button>
							<Button @click="togglePopup" icon="lucide-x" variant="subtle"></Button>
						</div>
					</div>
					<div class="flex-1 px-3 pb-3">
						<slot name="content"></slot>
					</div>
				</div>
			</div>
		</div>
	</teleport>
</template>

<script setup lang="ts">
import useBuilderStore from "@/stores/builderStore";
import { useEventListener } from "@vueuse/core";
import { BottomSheet } from "frappe-ui";
import { nextTick, onMounted, Ref, ref } from "vue";

const popover = ref(null) as Ref<HTMLElement | null>;
const builderStore = useBuilderStore();

const props = withDefaults(
	defineProps<{
		modelValue: boolean;
		width?: number;
		height?: number;
		placement?:
			| "top-left"
			| "top-right"
			| "bottom-left"
			| "bottom-right"
			| "center"
			| "top-middle"
			| "bottom-middle"
			| "middle-left"
			| "middle-right";
		placementOffset?: number;
		placementOffsetLeft?: number;
		placementOffsetTop?: number;
		clickOutsideToClose?: boolean;
		container?: HTMLElement | null;
		actionLabel?: string;
		actionHandler?: () => void;
	}>(),
	{
		width: 300,
		height: 200,
		clickOutsideToClose: false,
		placement: "top-left",
		placementOffset: 0,
	},
);

const emit = defineEmits(["update:modelValue"]);

const popoverContent = ref(null) as Ref<HTMLElement | null>;
const headerRef = ref<HTMLElement | null>(null);
const popupLeft = ref(1500);
const popupTop = ref(100);
const isDragging = ref(false);
const isTransitioning = ref(false);

let startX = 0;
let startY = 0;
let startLeft = 0;
let startTop = 0;

onMounted(async () => {
	await nextTick();
	setPosition();
});

const togglePopup = () => {
	emit("update:modelValue", !props.modelValue);
};

const startDrag = (event: MouseEvent) => {
	isDragging.value = true;
	startX = event.clientX;
	startY = event.clientY;
	startLeft = popupLeft.value;
	startTop = popupTop.value;

	document.addEventListener("mousemove", drag);
	document.addEventListener("mouseup", stopDrag, { once: true });
};

const drag = (event: MouseEvent) => {
	if (!isDragging.value || !popoverContent.value || !headerRef.value) return;

	const dx = event.clientX - startX;
	const dy = event.clientY - startY;

	popupTop.value = startTop + dy;
	popupLeft.value = startLeft + dx;
};

const stopDrag = () => {
	isDragging.value = false;
	document.removeEventListener("mousemove", drag);

	if (popoverContent.value && headerRef.value) {
		const headerHeight = headerRef.value.offsetHeight;
		const popupWidth = popoverContent.value.offsetWidth;

		const padding = 10;

		const minTop = 0 + padding;
		const maxTop = window.innerHeight - headerHeight - padding;
		const minLeft = 0 + padding;
		const maxLeft = window.innerWidth - popupWidth - padding;

		const clampedTop = Math.min(Math.max(popupTop.value, minTop), maxTop);
		const clampedLeft = Math.min(Math.max(popupLeft.value, minLeft), maxLeft);

		// transition if position needs adjustment
		if (clampedTop !== popupTop.value || clampedLeft !== popupLeft.value) {
			isTransitioning.value = true;
			popupTop.value = clampedTop;
			popupLeft.value = clampedLeft;

			setTimeout(() => {
				isTransitioning.value = false;
			}, 300);
		}
	}
};

const handleClickOutside = (event: Event) => {
	if (props.modelValue && popoverContent.value && !popoverContent.value.contains(event.target as Node)) {
		emit("update:modelValue", false);
	}
};

const setPosition = () => {
	if (props.container) {
		const { left, top, right, bottom } = props.container.getBoundingClientRect();
		const horizontalOffset = props.placementOffsetLeft ?? props.placementOffset;
		const verticalOffset = props.placementOffsetTop ?? props.placementOffset;
		switch (props.placement) {
			case "top-left":
				popupLeft.value = left + horizontalOffset;
				popupTop.value = top + verticalOffset;
				break;
			case "top-right":
				popupLeft.value = right - props.width - horizontalOffset;
				popupTop.value = top + verticalOffset;
				break;
			case "bottom-left":
				popupLeft.value = left + horizontalOffset;
				popupTop.value = bottom - props.height - verticalOffset;
				break;
			case "bottom-right":
				popupLeft.value = right - props.width - horizontalOffset;
				popupTop.value = bottom - props.height - verticalOffset;
				break;
			case "center":
				popupLeft.value = left + (right - left) / 2 - props.width / 2;
				popupTop.value = top + (bottom - top) / 2 - props.height / 2;
				break;
			case "top-middle":
				popupLeft.value = left + (right - left) / 2 - props.width / 2;
				popupTop.value = top + verticalOffset;
				break;
			case "bottom-middle":
				popupLeft.value = left + (right - left) / 2 - props.width / 2;
				popupTop.value = bottom - props.height - verticalOffset;
				break;
			case "middle-left":
				popupLeft.value = left + horizontalOffset;
				popupTop.value = top + (bottom - top) / 2 - props.height / 2;
				break;
			case "middle-right":
				popupLeft.value = right - props.width - horizontalOffset;
				popupTop.value = top + (bottom - top) / 2 - props.height / 2;
				break;
		}
	} else {
		const { innerWidth, innerHeight } = window;
		popupLeft.value = innerWidth / 2 - props.width / 2;
		popupTop.value = innerHeight / 2 - props.height / 2;
	}
};

if (props.clickOutsideToClose) {
	useEventListener(document, "click", handleClickOutside, {
		capture: true,
		passive: true,
	});
}

useEventListener(window, "resize", setPosition);
</script>
