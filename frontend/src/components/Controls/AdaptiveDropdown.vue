<template>
	<Dropdown v-if="!builderStore.isSmallScreen" v-model:open="open" :options="options" v-bind="$attrs">
		<template v-for="(_, name) in $slots" #[name]="scope">
			<slot :name="name" v-bind="scope ?? {}" />
		</template>
	</Dropdown>
	<template v-else>
		<!-- capture: triggers stop the click from reaching a parent link, which must not stop the sheet -->
		<span v-if="$slots.default" class="contents" @click.capture="open = true">
			<slot :open="open" />
		</span>
		<BottomSheet v-model:open="open" :title="title">
			<!-- div rows: as="button" would resolve to the globally registered Button -->
			<div role="menu" :aria-label="title" class="flex flex-col p-2 pb-8">
				<template v-for="(group, index) in groups" :key="index">
					<div v-if="index" class="mx-3 my-1 border-t border-outline-gray-1" />
					<div v-if="group.label" class="px-3 pb-1 pt-2 text-p-sm text-ink-gray-5">{{ group.label }}</div>
					<ItemListRow
						v-for="item in group.items"
						:key="item.label"
						size="lg"
						class="cursor-pointer"
						:class="{ '!text-ink-red-6': item.theme === 'red' }"
						role="menuitem"
						tabindex="0"
						:selected="item.selected"
						:disabled="item.disabled"
						@click="pick(item)"
						@keydown.enter="pick(item)">
						<template #prefix>
							<Icon v-if="typeof item.icon === 'string'" :icon="item.icon" class="size-4 text-ink-gray-6" />
							<component v-else-if="item.icon" :is="item.icon" class="size-4" />
						</template>
						{{ item.label }}
						<template #suffix>
							<span v-if="item.selected" class="lucide-check size-4 text-ink-gray-6" aria-hidden="true" />
						</template>
					</ItemListRow>
				</template>
			</div>
		</BottomSheet>
	</template>
</template>
<script setup lang="ts">
import useBuilderStore from "@/stores/builderStore";
import {
	BottomSheet,
	Dropdown,
	Icon,
	ItemListRow,
	type DropdownActionOption,
	type DropdownOption,
	type DropdownOptions,
} from "frappe-ui";
import { computed } from "vue";

defineOptions({ inheritAttrs: false });
const props = defineProps<{ options: DropdownOptions; title?: string }>();
const open = defineModel<boolean>("open", { default: false });
const builderStore = useBuilderStore();

type SheetGroup = { label: string; items: DropdownActionOption[] };

const isShown = (option: DropdownOption) => !option.condition || option.condition();

// a phone has no room for a flyout, so a submenu shows as a group of its own
function toGroups(label: string, options: DropdownOption[]): SheetGroup[] {
	const shown = options.filter(isShown);
	const items = shown.filter((option) => !option.submenu) as DropdownActionOption[];
	const submenus = shown.flatMap((option) =>
		option.submenu ? toGroups(option.label, option.submenu as DropdownOption[]) : [],
	);
	return [{ label, items }, ...submenus].filter((group) => group.items.length);
}

const groups = computed(() => {
	const hasGroups = props.options.some((option) => "group" in option);
	if (!hasGroups) return toGroups("", props.options as DropdownOption[]);
	return props.options.flatMap((option) =>
		"group" in option
			? toGroups(option.hideLabel ? "" : option.group, option.options)
			: toGroups("", [option]),
	);
});

function pick(item: DropdownActionOption) {
	if (item.disabled) return;
	item.onClick?.(new Event("click"));
	open.value = false;
}
</script>
