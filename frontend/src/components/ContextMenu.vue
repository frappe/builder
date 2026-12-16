<template>
	<AdaptiveDropdown v-if="builderStore.isSmallScreen" v-model:open="visible" :options="sheetOptions" />
	<DropdownMenuRoot v-else v-model:open="visible">
		<DropdownMenuTrigger as-child>
			<span class="fixed size-0" :style="{ top: currentPosY + 'px', left: currentPosX + 'px' }" />
		</DropdownMenuTrigger>
		<DropdownMenuPortal>
			<DropdownMenuContent
				class="z-50 min-w-[120px] rounded-6 bg-surface-base p-1 text-sm shadow-xl"
				:side-offset="0"
				align="start"
				avoid-collisions>
				<DropdownMenuItem
					v-for="(option, index) in options"
					:key="index"
					v-show="!option.condition || option.condition(props.context)"
					class="block cursor-pointer rounded-4 px-3 py-1.5 text-ink-gray-9 outline-none data-[highlighted]:bg-surface-gray-4"
					:class="{ '!cursor-default !text-ink-gray-4': option.disabled?.(props.context) }"
					:disabled="option.disabled?.(props.context)"
					@select="handleClick(option.action)">
					{{ option.label }}
				</DropdownMenuItem>
			</DropdownMenuContent>
		</DropdownMenuPortal>
	</DropdownMenuRoot>
</template>
<script setup lang="ts">
import AdaptiveDropdown from "@/components/Controls/AdaptiveDropdown.vue";
import useBuilderStore from "@/stores/builderStore";
import {
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuPortal,
	DropdownMenuRoot,
	DropdownMenuTrigger,
} from "reka-ui";
import { computed, ref, watch } from "vue";

// each caller types its own option list. A generic here would break
// InstanceType<typeof ContextMenu>, which all three callers use.
interface ContextMenuOption {
	label: string;
	action: (context: any) => void;
	condition?: (context: any) => boolean;
	disabled?: (context: any) => boolean;
}

const props = withDefaults(
	defineProps<{
		posX?: number;
		posY?: number;
		options?: ContextMenuOption[];
		// callers whose items close over their own scope pass nothing
		context?: unknown;
	}>(),
	{
		posX: 0,
		posY: 0,
		options: () => [],
	},
);

const emit = defineEmits({
	select: (action: (context: any) => void) => action,
	hide: () => true,
});

const visible = ref(false);
const builderStore = useBuilderStore();
// a phone shows the menu as a sheet, as it shows its other menus.
// Only while open: the items read a context that show() sets.
const sheetOptions = computed(() =>
	(visible.value ? props.options : []).map((option) => ({
		label: option.label,
		condition: () => !option.condition || option.condition(props.context),
		disabled: option.disabled?.(props.context),
		onClick: () => handleClick(option.action),
	})),
);
const internalPosX = ref(0);
const internalPosY = ref(0);

const currentPosX = computed(() => internalPosX.value || props.posX);
const currentPosY = computed(() => internalPosY.value || props.posY);

watch(visible, (open) => {
	if (!open) emit("hide");
});

const handleClick = (action: (context: any) => void) => {
	action(props.context);
	emit("select", action);
};

const show = (event: MouseEvent) => {
	internalPosX.value = event.pageX;
	internalPosY.value = event.pageY;
	visible.value = true;
	event.preventDefault();
	event.stopPropagation();
};

const hide = () => {
	visible.value = false;
};

defineExpose({
	show,
	hide,
	visible,
});
</script>
