<template>
	<!-- a long "Replace on N pages" wraps to its own line rather than squeezing the input -->
	<div v-if="replaceOpen" class="flex flex-wrap items-center justify-end gap-1 pl-6">
		<div class="min-w-[7.5rem] flex-1">
			<SearchTokenField
				v-if="replace.token"
				ref="tokenField"
				:token="replace.token"
				@clear="backToText"
				@keydown="onKeydown" />
			<BuilderInput
				v-else
				ref="input"
				type="text"
				:placeholder="__('Replace')"
				:modelValue="replace.text"
				hideClearButton
				hideArrows
				class="[&_input]:!pr-7"
				@input="setText"
				@keydown="onKeydown">
				<template #suffix>
					<SearchToggle
						v-model="options.preserveCase"
						icon="lucide-case-upper"
						:label="__('Preserve case in text and layer names')" />
				</template>
			</BuilderInput>
		</div>
		<TokenPicker
			:modelValue="replace.token"
			:label="__('Replace with a token')"
			:highlight="suggestToken"
			@pick="pickToken" />
		<Button
			class="shrink-0"
			:label="label"
			:theme="deletes ? 'red' : 'gray'"
			:loading="replacing"
			:disabled="!hasReplaceable || searchingPages"
			@click="replaceAll" />
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { isCtrlOrCmd } from "@/utils/helpers";
import { computed, nextTick, ref, watch, type ComponentPublicInstance } from "vue";
import SearchTokenField from "./SearchTokenField.vue";
import SearchToggle from "./SearchToggle.vue";
import TokenPicker from "./TokenPicker.vue";
import { injectSearch } from "./useSearch";

const {
	replace,
	options,
	replaceOpen,
	deletes,
	suggestToken,
	replaceFocusRequests,
	hasReplaceable,
	replaceablePages,
	touchesOtherPages,
	searchingPages,
	replacing,
	replaceAll,
	replaceCurrent,
	undoReplaceKey,
} = injectSearch();

const input = ref<ComponentPublicInstance | null>(null);
const tokenField = ref<InstanceType<typeof SearchTokenField> | null>(null);

const label = computed(() => {
	const pages = replaceablePages.value.size;
	if (deletes.value) {
		if (!touchesOtherPages.value) return __("Delete all");
		return pages === 1 ? __("Delete on 1 page") : __("Delete on {0} pages", [pages]);
	}
	if (!touchesOtherPages.value) return __("Replace all");
	return pages === 1 ? __("Replace on 1 page") : __("Replace on {0} pages", [pages]);
});

function focus() {
	if (replace.token) return tokenField.value?.focus();
	(input.value?.$el.querySelector("input") as HTMLInputElement | null)?.focus();
}

function setText(text: string) {
	replace.text = text;
	suggestToken.value = false;
}

function pickToken(name: string) {
	replace.token = name;
	suggestToken.value = false;
	nextTick(focus);
}

function backToText() {
	replace.token = null;
	nextTick(focus);
}

function onKeydown(event: KeyboardEvent) {
	if (undoReplaceKey(event)) return;
	if (event.key === "Escape") {
		event.stopPropagation();
		(event.target as HTMLElement).blur();
	}
	if (event.key !== "Enter" || event.isComposing) return;
	event.preventDefault();
	if (isCtrlOrCmd(event)) replaceAll();
	else replaceCurrent();
}

watch(replaceFocusRequests, () => nextTick(focus));
</script>
