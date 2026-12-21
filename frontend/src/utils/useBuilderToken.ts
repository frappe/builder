import builderTokenStore from "@/data/builderToken";
import usePageStore from "@/stores/pageStore";
import { BuilderToken } from "@/types/doctypes";
import { historyTimestamp } from "@/utils/historyTimestamp";
import { call, toast } from "frappe-ui";
import { computed, ref } from "vue";

export const defaultBuilderToken = {
	token_name: "",
	value: "#000000",
	type: "Color" as const,
	dark_value: undefined as string | undefined,
	group: undefined as string | undefined,
};

// legacy rows can carry a blank or lower-cased type; everything reads it through here
export const tokenType = (token: Partial<BuilderToken>): NonNullable<BuilderToken["type"]> => {
	const type = (token.type || "Color").toLowerCase();
	if (type === "font") return "Font";
	if (type === "dimension") return "Dimension";
	return "Color";
};

type TokenFields = Pick<BuilderToken, "token_name" | "value" | "dark_value" | "group">;

const SYNCED_FIELDS = ["token_name", "value", "dark_value", "group", "type"] as const;
const isSameToken = (token?: Partial<BuilderToken>, other?: Partial<BuilderToken>) =>
	!!token && !!other && SYNCED_FIELDS.every((key) => (token[key] || "") === (other[key] || ""));
type TokenChange = { name: string; before: TokenFields; after: TokenFields };
type TokenHistoryEntry = { changes: TokenChange[]; at: number };

let instance: ReturnType<typeof builderTokenComposable> | null = null;

function builderTokenComposable() {
	const cssVariables = computed(() => {
		return (builderTokenStore.data || []).reduce(
			(obj: Record<string, string>, builderToken: BuilderToken) => {
				if (!builderToken.name || !builderToken.value) return obj;
				obj[`--${builderToken.name}`] = builderToken.value;
				return obj;
			},
			{},
		);
	});

	const darkCssVariables = computed(() => {
		return (builderTokenStore.data || []).reduce(
			(obj: Record<string, string>, builderToken: BuilderToken) => {
				if (!builderToken.name || !builderToken.dark_value) return obj;
				obj[`--${builderToken.name}`] = builderToken.dark_value;
				return obj;
			},
			{},
		);
	});

	// extracts the variable key (e.g. "--uuid") from values like "var(--uuid)" or "--uuid"
	const extractVariableKey = (value: string): string | null => {
		if (!value || value.startsWith("#")) {
			return null;
		}

		let variableName = value;
		if (variableName.startsWith("var(--")) {
			const match = variableName.match(/^var\(\s*(--[^) ,]+)/);
			variableName = match ? match[1] : variableName;
		} else if (!variableName.startsWith("--")) {
			return null;
		}

		return variableName;
	};

	const resolveVariableValue = (value: string, isDarkMode = false): string => {
		const key = extractVariableKey(value);
		if (!key) {
			return value;
		}

		const variables = isDarkMode ? darkCssVariables.value : cssVariables.value;
		return variables[key] ?? cssVariables.value[key] ?? value;
	};

	const getVariableName = (value: string): string | null => {
		const key = extractVariableKey(value);
		if (!key) {
			return null;
		}

		const name = key.slice(2);
		const variable = (builderTokenStore.data || []).find(
			(builderToken: BuilderToken) => builderToken.name === name,
		);
		return variable?.token_name || null;
	};

	const createVariable = async (builderToken: Partial<BuilderToken>) => {
		if (!builderToken.token_name || !builderToken.value) {
			throw new Error("Variable name and value are required");
		}
		return await builderTokenStore.insert.submit({
			...defaultBuilderToken,
			...builderToken,
		});
	};

	let pendingUpdates: Promise<unknown> = Promise.resolve();
	// so that the realtime echo of this tab's own save is not taken for an outside change
	const lastSavedTokens = new Map<string, Partial<BuilderToken>>();

	const updateVariable = async (builderToken: Partial<BuilderToken>) => {
		if (!builderToken.name || !builderToken.token_name || !builderToken.value) {
			throw new Error("Variable name, id and value are required");
		}
		const fields = { ...builderToken };
		lastSavedTokens.set(builderToken.name, fields);
		// A save already in flight must finish before undo or redo writes its replacement.
		const update = pendingUpdates.then(() => builderTokenStore.setValue.submit(fields));
		pendingUpdates = update.catch(() => {});
		return await update;
	};

	const deleteVariable = async (name: string) => {
		if (!name) {
			throw new Error("Variable name is required");
		}
		await builderTokenStore.delete.submit(name);
		forgetTokenHistory([name]);
	};

	// the newest sync of each token: a reply that lands after a newer one is dropped
	const tokenSyncs = new Map<string, number>();

	// The store loads once, so a token saved elsewhere (an MCP client, Desk, another tab)
	// reaches the canvas only through this. One row is fetched, so a token being dragged
	// in a picker keeps its unsaved value.
	const syncToken = async (name: string) => {
		const sync = (tokenSyncs.get(name) || 0) + 1;
		tokenSyncs.set(name, sync);
		await pendingUpdates;
		const [row] = await call<BuilderToken[]>("frappe.client.get_list", {
			doctype: "Builder Token",
			fields: builderTokenStore.fields,
			filters: { name },
			limit_page_length: 1,
		});
		if (tokenSyncs.get(name) !== sync) return;
		const current = (builderTokenStore.data || []).find((token: BuilderToken) => token.name === name);
		if (!row && !current) return;
		if (row && (isSameToken(row, current) || isSameToken(row, lastSavedTokens.get(name)))) return;
		writeToken(name, row);
		// the outside change replaced this tab's last save, so a later row equal to it is not an echo
		lastSavedTokens.delete(name);
		forgetTokenHistory([name]);
	};

	const writeToken = (name: string, row: BuilderToken | undefined) => {
		const tokens: BuilderToken[] = builderTokenStore.data || [];
		if (!row) builderTokenStore.data = tokens.filter((token) => token.name !== name);
		else if (tokens.some((token) => token.name === name))
			builderTokenStore.data = tokens.map((token) => (token.name === name ? row : token));
		else builderTokenStore.data = [row, ...tokens];
	};

	// a page-only restore makes token copies; only the page whose blocks use one can pick it
	const pickableTokens = computed(() => {
		const page = usePageStore().activePage;
		const blocks = page?.draft_blocks || page?.blocks || "";
		const tokens: BuilderToken[] = builderTokenStore.data || [];
		return tokens.filter((token) => !token.copy_of || blocks.includes(`--${token.name}`));
	});

	const fontTokens = computed(() =>
		pickableTokens.value.filter((t: BuilderToken) => tokenType(t) === "Font" && t.value),
	);

	const tokenUndoStack: TokenHistoryEntry[] = [];
	const tokenRedoStack: TokenHistoryEntry[] = [];
	const tokenEditVersion = ref(0);
	const pendingEditFlushes = new Set<() => void>();
	const flushPendingEdits = () => pendingEditFlushes.forEach((flush) => flush());

	const clearTokenRedo = () => {
		tokenRedoStack.length = 0;
	};

	const clearTokenHistory = () => {
		tokenUndoStack.length = 0;
		clearTokenRedo();
	};

	const forgetTokenHistory = (names: string[]) => {
		const forgotten = new Set(names);
		for (const stack of [tokenUndoStack, tokenRedoStack]) {
			const kept = stack
				.map((entry) => ({
					...entry,
					changes: entry.changes.filter((change) => !forgotten.has(change.name)),
				}))
				.filter((entry) => entry.changes.length);
			stack.splice(0, stack.length, ...kept);
		}
	};

	const recordTokenChange = (changes: TokenChange[], at = historyTimestamp()) => {
		const changed = changes.filter(({ before, after }) =>
			(Object.keys(after) as (keyof TokenFields)[]).some((key) => before[key] !== after[key]),
		);
		if (!changed.length) return;
		tokenUndoStack.unshift({ changes: changed, at });
		clearTokenRedo();
		tokenEditVersion.value++;
	};

	const moveTokenChange = (from: TokenHistoryEntry[], to: TokenHistoryEntry[], side: "before" | "after") => {
		const entry = from.shift();
		if (!entry) return;
		to.unshift({ ...entry, at: historyTimestamp() });
		const values = new Map(entry.changes.map((change) => [change.name, change[side]]));
		builderTokenStore.data = (builderTokenStore.data || []).map((token: BuilderToken) =>
			values.has(token.name) ? { ...token, ...values.get(token.name) } : token,
		);
		for (const [name, fields] of values) {
			updateVariable({ name, ...fields }).catch((error) =>
				toast.error((error as Error).message || "Failed to update variable"),
			);
		}
	};

	return {
		cssVariables,
		darkCssVariables,
		fontTokens,
		resolveVariableValue,
		getVariableName,
		createVariable,
		updateVariable,
		deleteVariable,
		syncToken,
		recordTokenChange,
		clearTokenRedo,
		clearTokenHistory,
		forgetTokenHistory,
		pendingEditFlushes,
		flushPendingEdits,
		undoTokenChange: () => moveTokenChange(tokenUndoStack, tokenRedoStack, "before"),
		redoTokenChange: () => moveTokenChange(tokenRedoStack, tokenUndoStack, "after"),
		lastTokenUndoAt: () => tokenUndoStack[0]?.at ?? 0,
		lastTokenRedoAt: () => tokenRedoStack[0]?.at ?? 0,
		tokenEditVersion,
		pickableTokens,
		variables: computed({
			get: () => (builderTokenStore.data as BuilderToken[]) || [],
			set: (value: BuilderToken[]) => {
				builderTokenStore.data = value;
			},
		}),
	};
}

export function useBuilderToken() {
	if (instance) return instance;
	instance = builderTokenComposable();
	return instance;
}
