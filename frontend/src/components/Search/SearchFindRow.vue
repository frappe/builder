<template>
	<div class="flex flex-col gap-1.5">
		<div class="flex items-center gap-1">
			<Tooltip :text="replaceOpen ? __('Hide Replace') : __('Show Replace')" :disabled="!canReplace">
				<button
					type="button"
					class="grid size-5 shrink-0 place-items-center rounded-3 text-ink-gray-5 hover:bg-surface-gray-2 hover:text-ink-gray-8 disabled:invisible"
					:disabled="!canReplace"
					:aria-label="__('Toggle Replace')"
					:aria-expanded="replaceOpen"
					@click="toggleReplace">
					<span
						:class="[replaceOpen ? 'lucide-chevron-down' : 'lucide-chevron-right', 'size-3.5']"
						aria-hidden="true" />
				</button>
			</Tooltip>
			<div class="min-w-0 flex-1" @focusin="focused = true" @focusout="focused = false">
				<SearchTokenField
					v-if="find.token"
					ref="tokenField"
					:token="find.token"
					@clear="backToText"
					@keydown="onKeydown" />
				<BuilderInput
					v-else
					ref="input"
					type="text"
					:placeholder="__('Search')"
					:modelValue="find.text"
					hideClearButton
					hideArrows
					class="[&_input]:!pr-[4.75rem]"
					:class="{
						'[&_input]:!border-outline-red-3 [&_input]:!ring-1 [&_input]:!ring-outline-red-3': query.error,
					}"
					@input="setText"
					@keydown="onKeydown">
					<template #suffix>
						<SearchToggle
							v-model="options.matchCase"
							icon="lucide-case-sensitive"
							:label="__('Match case')" />
						<SearchToggle v-model="options.wholeWord" icon="lucide-whole-word" :label="__('Whole word')" />
						<SearchToggle v-model="options.regex" icon="lucide-regex" :label="__('Regular expression')" />
					</template>
				</BuilderInput>
			</div>
			<TokenPicker :modelValue="find.token" :label="__('Find a token')" @pick="pickToken" />
		</div>
		<p v-if="query.error" class="truncate pl-6 text-xs text-ink-red-6" :title="query.error">
			{{ query.error }}
		</p>
		<div
			v-if="focused && suggestions.length"
			class="ml-6 flex flex-col rounded-4 border border-outline-gray-1 p-0.5">
			<button
				v-for="token in suggestions"
				:key="token.name"
				type="button"
				class="flex h-6 items-center gap-1.5 rounded-3 px-1.5 text-left text-sm hover:bg-surface-gray-2"
				@mousedown.prevent
				@click="pickToken(token.name)">
				<span class="shrink-0 text-ink-gray-5">{{ __("Token") }}</span>
				<TokenSwatch :token="token.name" />
				<span class="truncate text-ink-gray-8">{{ tokenLabel(token) }}</span>
			</button>
		</div>
	</div>
</template>
<script setup lang="ts">
import { __ } from "@/translation";
import { isCtrlOrCmd } from "@/utils/helpers";
import { Tooltip } from "frappe-ui";
import { computed, nextTick, ref, watch, type ComponentPublicInstance } from "vue";
import SearchTokenField from "./SearchTokenField.vue";
import SearchToggle from "./SearchToggle.vue";
import TokenPicker from "./TokenPicker.vue";
import TokenSwatch from "./TokenSwatch.vue";
import { injectSearch } from "./useSearch";
import { tokenLabel, useSearchTokens } from "./useSearchTokens";

const {
	find,
	options,
	query,
	showReplace,
	replaceOpen,
	canReplace,
	suggestToken,
	isOpen,
	focusRequests,
	step,
	replaceAll,
	undoReplaceKey,
	replaceFocusRequests,
} = injectSearch();
const tokens = useSearchTokens();

const input = ref<ComponentPublicInstance | null>(null);
const tokenField = ref<InstanceType<typeof SearchTokenField> | null>(null);
const focused = ref(false);

const suggestions = computed(() => (find.token || options.regex ? [] : tokens.suggestions(find.text)));

function focus() {
	if (find.token) return tokenField.value?.focus();
	const element = input.value?.$el.querySelector("input") as HTMLInputElement | null;
	element?.focus();
	element?.select();
}

function toggleReplace() {
	showReplace.value = !showReplace.value;
	if (showReplace.value) replaceFocusRequests.value++;
}

// typed text is a search of its own, no longer the exact one an overview item set up
function setText(text: string) {
	find.text = text;
	options.wholeValue = [];
	options.wholeUrl = false;
	suggestToken.value = false;
}

function pickToken(name: string) {
	find.token = name;
	suggestToken.value = false;
	nextTick(focus);
}

function backToText() {
	find.token = null;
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
	if (!isCtrlOrCmd(event)) step(event.shiftKey ? -1 : 1);
	else if (replaceOpen.value) replaceAll();
}

watch(
	[focusRequests, isOpen],
	() => {
		if (isOpen.value) nextTick(focus);
	},
	{ immediate: true },
);
</script>
