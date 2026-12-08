import builderTokens from "@/data/builderToken";
import useBuilderStore from "@/stores/builderStore";
import { __ } from "@/translation";
import type { BuilderToken } from "@/types/doctypes";
import { tokenType, useBuilderToken } from "@/utils/useBuilderToken";
import { computed } from "vue";

const MAX_SUGGESTIONS = 5;

export const tokenLabel = (token: BuilderToken) =>
	token.group ? `${token.group}/${token.token_name}` : token.token_name;

function createSearchTokens() {
	const builderStore = useBuilderStore();
	const { resolveVariableValue } = useBuilderToken();

	const tokens = computed(() => (builderTokens.data || []) as BuilderToken[]);
	const byName = computed(() => new Map(tokens.value.map((token) => [token.name, token])));

	const find = (name: string) => byName.value.get(name);

	const label = (name: string) => {
		const token = find(name);
		return token ? tokenLabel(token) : __("Missing token");
	};

	const swatch = (name: string) => {
		const token = find(name);
		if (!token || tokenType(token) !== "Color") return undefined;
		return resolveVariableValue(`var(--${name})`, builderStore.canvasDarkMode);
	};

	const suggestions = (text: string) => {
		const term = text.trim().toLowerCase();
		if (term.length < 2) return [];
		return tokens.value
			.filter((token) => tokenLabel(token).toLowerCase().includes(term))
			.slice(0, MAX_SUGGESTIONS);
	};

	return { tokens, find, label, swatch, suggestions };
}

let searchTokens: ReturnType<typeof createSearchTokens> | null = null;

// design tokens as the search panel shows them: by doc name, with a label and a swatch.
// Shared, so the swatches and pills on every row read one lookup.
export function useSearchTokens() {
	searchTokens ??= createSearchTokens();
	return searchTokens;
}
