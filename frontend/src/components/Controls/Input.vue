<template>
	<div ref="containerRef" class="group relative w-full" :class="[paddingClass, { disabled }]">
		<Select
			v-if="type === 'select'"
			:modelValue="data as string"
			@update:modelValue="(value) => (data = value as typeof data)"
			:disabled="disabled"
			v-bind="attrs" />
		<FormControl
			v-else
			:type="type"
			@change="triggerUpdate"
			@paste="triggerUpdate"
			@cut="triggerUpdate"
			@focus="handleFocus"
			@keydown="commitBeforeSave"
			@input="($event: Event) => emit('input', ($event.target as HTMLInputElement).value)"
			autocomplete="off"
			:autofocus="autofocus"
			:disabled="disabled"
			v-bind="attrs"
			:modelValue="data">
			<template #prefix v-if="$slots.prefix">
				<slot name="prefix" />
			</template>
			<template #description v-if="$slots.description">
				<slot name="description" />
			</template>
			<template #suffix v-if="hasSuffix">
				<div class="flex items-center gap-0.5">
					<NumberArrows
						:modelValue="hasNumber"
						v-if="canShowArrows"
						@increment="incrementValue"
						@decrement="decrementValue" />

					<slot v-if="$slots.suffix" name="suffix" />

					<button
						v-if="hasClearButton"
						class="cursor-pointer text-ink-gray-4 hover:text-ink-gray-5"
						tabindex="-1"
						@click="clearValue">
						<span class="lucide-x size-3.5" />
					</button>
				</div>
			</template>
		</FormControl>
		<span v-if="hasOverflow" class="input-overflow-fade" :style="fadeStyle" aria-hidden="true" />
	</div>
</template>
<script lang="ts" setup>
import NumberArrows from "@/components/Controls/NumberArrows.vue";
import { isCtrlOrCmd } from "@/utils/helpers";
import { useNumberInput } from "@/utils/useNumberInput";
import { useDebounceFn, useResizeObserver, useVModel } from "@vueuse/core";
import { Select } from "frappe-ui";
import { computed, nextTick, onMounted, onUnmounted, ref, useAttrs, useSlots, watch } from "vue";

const props = withDefaults(
	defineProps<{
		modelValue?: string | number | boolean | null;
		type?: string;
		hideClearButton?: boolean;
		hideArrows?: boolean;
		autofocus?: boolean;
		disabled?: boolean;
		selectOnFocus?: boolean;
	}>(),
	{
		type: "text",
		modelValue: "",
		selectOnFocus: true,
	},
);
const emit = defineEmits(["update:modelValue", "input"]);
const data = useVModel(props, "modelValue", emit);

interface UseNumberInputOptions {
	getValue: () => string | number | boolean | null | undefined;
	setValue: (value: string) => void;
	getAttrs?: () => Record<string, unknown>;
}

const isStrictNumber = computed(() => {
	// Controls like grid Columns/Rows bind a plain number, not a string.
	if (typeof data.value === "number") return Number.isFinite(data.value);
	if (typeof data.value !== "string") return false;

	return /^\d*\.?\d+(px|%|em|rem)?$/.test(data.value.trim());
});

defineOptions({
	inheritAttrs: false,
});

const attrs = useAttrs();
const slots = useSlots();

const containerRef = ref<HTMLElement | null>(null);
const containerWidth = ref(Infinity);

const hasOverflow = ref(false);

const fadeStyle = ref({ top: "0px", height: "0px" });

const checkOverflow = () => {
	const container = containerRef.value;
	const input = container?.querySelector("input");
	hasOverflow.value = !!input && input.scrollWidth > input.clientWidth;
	if (!container || !input || !hasOverflow.value) return;
	// the container also holds the label/description, so size the fade to the input row alone
	const top = input.getBoundingClientRect().top - container.getBoundingClientRect().top;
	fadeStyle.value = { top: `${top + 1}px`, height: `${input.offsetHeight - 2}px` };
};

const checkOverflowAfterRender = () => void nextTick(checkOverflow);

useResizeObserver(containerRef, (entries) => {
	containerWidth.value = entries[0].contentRect.width;
	checkOverflowAfterRender();
});

onMounted(() => {
	checkOverflowAfterRender();
});

const canShowArrows = computed(
	() =>
		!props.disabled &&
		!props.hideArrows &&
		hasNumber.value &&
		isStrictNumber.value &&
		containerWidth.value >= 60,
);

const hasClearButton = computed(
	() =>
		!["select", "checkbox"].includes(props.type) && !props.hideClearButton && !!data.value && !props.disabled,
);

const hasSuffix = computed(() => canShowArrows.value || hasClearButton.value || !!slots.suffix);

const paddingClass = computed(() => {
	if (canShowArrows.value && hasClearButton.value) return "has-both-suffix";
	if (canShowArrows.value && !hasClearButton.value) return "arrows-only-suffix";
	if (!canShowArrows.value && hasClearButton.value) return "cross-only-suffix";
	return "";
});

const { hasNumber, incrementValue, decrementValue } = useNumberInput({
	getValue: () => data.value,
	setValue: (v) => {
		data.value = v;
		emit("update:modelValue", v);
	},
	getAttrs: () => attrs,
});

watch([data, paddingClass], checkOverflowAfterRender, { flush: "post" });

const clearValue = () => {
	data.value = "";
	emit("update:modelValue", "");
	emit("input", "");
};

const triggerUpdate = useDebounceFn(($event: Event) => {
	if (props.type === "checkbox") {
		emit("update:modelValue", ($event.target as HTMLInputElement).checked);
	} else {
		emit("update:modelValue", ($event.target as HTMLInputElement).value);
	}
}, 100);

// Ctrl/Cmd+S saves before the change event commits the typed value
const commitBeforeSave = ($event: KeyboardEvent) => {
	const target = $event.target as HTMLInputElement;
	if (!isCtrlOrCmd($event) || $event.key.toLowerCase() !== "s") return;
	if (!target.matches("input:not([type='checkbox']), textarea")) return;
	if (target.value !== String(data.value ?? "")) emit("update:modelValue", target.value);
};

// select() also focuses, so an input that lost focus before its timer ran would take it back, and two
// inputs focused in one go would keep taking it from each other
const handleFocus = ($event: Event) => {
	if (props.selectOnFocus && !props.disabled && props.type !== "checkbox") {
		const target = $event.target as HTMLInputElement;
		setTimeout(() => document.activeElement === target && target.select());
	}
};
</script>

<style>
input[type="number"]::-webkit-outer-spin-button,
input[type="number"]::-webkit-inner-spin-button {
	-webkit-appearance: none !important;
	margin: 0 !important;
}

input[type="number"] {
	-moz-appearance: textfield !important;
	appearance: textfield !important;
}
</style>

<style scoped>
.arrows-only-suffix :deep(input + div) {
	padding-inline-end: 3px;
}

.arrows-only-suffix :deep(input) {
	padding-inline-end: 3px;
}

.arrows-only-suffix:hover :deep(input) {
	padding-right: 1.4rem !important;
}

.cross-only-suffix :deep(input) {
	padding-right: 1.8rem !important;
}

.has-both-suffix :deep(input) {
	padding-right: 1.5rem !important;
}

.has-both-suffix:hover :deep(input) {
	padding-right: 2.8rem !important;
}

.input-overflow-fade {
	--fade-color: var(--surface-gray-2);

	pointer-events: none;
	position: absolute;
	right: 0px;
	z-index: 10;
	width: 1rem;
	background: linear-gradient(to right, transparent, var(--fade-color) 75%);
}

.group:hover > .input-overflow-fade {
	--fade-color: var(--surface-gray-3);
}

.group:focus-within > .input-overflow-fade {
	display: none;
}

.group.disabled > .input-overflow-fade {
	--fade-color: var(--surface-gray-1);
}

.cross-only-suffix > .input-overflow-fade {
	right: 1.8rem;
}

.arrows-only-suffix > .input-overflow-fade {
	right: 3px;
}

.arrows-only-suffix:hover > .input-overflow-fade {
	right: 1.4rem;
}

.has-both-suffix > .input-overflow-fade {
	right: 1.5rem;
}

.has-both-suffix:hover > .input-overflow-fade {
	right: 2.8rem;
}

.group :deep(input + div) {
	z-index: 20;
}
</style>
