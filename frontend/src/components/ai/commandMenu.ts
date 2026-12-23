import { slashCommands } from "@/components/ai/slashCommands";
import { getErrorMessage } from "@/utils/helpers";
import { computed, ref, shallowRef, watch, type Ref } from "vue";

/** One row, in frappe-ui menu terms: the description sits under the label, and the
 * suffix is a tick (selected), a switch (switchValue) or a chevron (submenu). */
export type MenuItem = {
	key: string;
	label: string;
	description?: string;
	icon?: string;
	/** the current choice, like the model in use */
	selected?: boolean;
	/** a quiet word at the row's end, like what a model costs in credits ("0.5×") */
	hint?: string;
	/** an on/off row; choosing it flips the value */
	switchValue?: boolean;
	/** choosing it opens another level */
	submenu?: boolean;
	theme?: "red";
	/** the label over a run of rows; consecutive rows with the same group and section render as one block */
	group?: string;
	/** splits a group into blocks with a rule between them and no label of their own, like a provider's labs */
	section?: string;
	/** stays listed whatever the filter, like the way to add what the filter didn't find */
	pinned?: boolean;
	run: () => MenuStep | Promise<MenuStep>;
};

/** A level is a list to pick from, or a single field to fill in (an API key, a URL). */
export type MenuLevel = {
	title: string;
	note?: string;
	/** starts the list filtered, e.g. "glm" for "/model glm" */
	query?: string;
	items?: () => MenuItem[] | Promise<MenuItem[]>;
	input?: { placeholder: string; secret?: boolean; submit: (value: string) => MenuStep | Promise<MenuStep> };
	empty?: string;
	/** for a level that waits on something outside the menu, like a sign-in tab; returns its cleanup */
	start?: (menu: CommandMenu) => (() => void) | void;
};

/** What a choice leads to: a deeper level, this level again (re-read), the one above
 * (or several, after deleting what the level showed), or closing. */
export type MenuStep = MenuLevel | "stay" | "back" | { back: number } | void;

export type CommandMenu = ReturnType<typeof useCommandMenu>;

/** progress is a wait the menu can't hurry, like a sign-in being approved elsewhere */
export type NoteTone = "info" | "error" | "progress";

/** The "/" menu over the composer. Typing "/" lists the commands; a command can open
 * levels of its own, and the composer text filters whichever list is showing. */
export function useCommandMenu(prompt: Ref<string>) {
	const stack = shallowRef<MenuLevel[]>([]);
	const items = shallowRef<MenuItem[]>([]);
	const note = ref("");
	const noteTone = ref<NoteTone>("info");
	const busy = ref(false);
	const activeIndex = ref(0);
	const dismissed = ref(false);
	let stopLevel: (() => void) | void;

	// the command list as a level of its own: every menu leads back to it, so Back always
	// has somewhere to go, even from a menu opened straight from a button
	const root: MenuLevel = {
		title: "Commands",
		items: () => commandItems({ name: "", arg: "", hasArg: false }),
	};

	const level = computed(() => stack.value.at(-1) ?? null);
	const atRoot = computed(() => level.value === root);
	const typed = computed(() => (stack.value.length ? null : parseSlash(prompt.value)));
	const rootItems = computed(() => (typed.value ? commandItems(typed.value) : []));
	const visibleItems = computed(() =>
		level.value ? filterItems(items.value, prompt.value) : rootItems.value,
	);
	const isOpen = computed(() => !!level.value || (!dismissed.value && rootItems.value.length > 0));

	watch(prompt, () => {
		activeIndex.value = 0;
		if (!level.value) dismissed.value = false;
	});

	// a level borrows the composer for its filter, so a draft typed before opening is set aside
	let draft = "";

	async function open(next: MenuLevel) {
		// only the "/model" being run is spent; a draft that merely starts with a slash is kept
		if (!stack.value.length) draft = rootItems.value.length ? "" : prompt.value;
		stack.value = [...stack.value, next];
		await enter();
	}

	/** A button's menu: a second click closes it, and another button's menu takes its place
	 * instead of stacking on it. The button sits in the composer, so clicking it never dismisses. */
	async function toggle(next: MenuLevel) {
		const showing = stack.value[0]?.title === next.title;
		if (stack.value.length) close();
		if (!showing) await open(next);
	}

	async function replace(next: MenuLevel) {
		stack.value = [...stack.value.slice(0, -1), next];
		await enter();
	}

	async function back(levels = 1) {
		// close() needs the stack intact to know a level held the composer
		if (atRoot.value) return close();
		stopLevel?.();
		const rest = stack.value.slice(0, -levels);
		stack.value = rest.length ? rest : [root];
		await enter();
	}

	function close() {
		stopLevel?.();
		// inside a level the composer text was the menu's filter, and at the root a command;
		// anything else is the user's own draft and stays
		if (stack.value.length || rootItems.value.length) prompt.value = draft;
		draft = "";
		stack.value = [];
		items.value = [];
		note.value = "";
	}

	/** A click away from the composer: a level closes, and a typed "/" command keeps its text. */
	function dismiss() {
		if (level.value) close();
		else dismissed.value = true;
	}

	async function enter() {
		stopLevel?.();
		const entered = level.value;
		prompt.value = entered?.query ?? "";
		activeIndex.value = 0;
		setNote(entered?.note ?? "");
		stopLevel = entered?.start?.(menu);
		await reload();
		// a list opens on its current choice, like the model in use
		const current = visibleItems.value.findIndex((item) => item.selected);
		if (level.value === entered && current > 0) activeIndex.value = current;
	}

	async function reload() {
		const current = level.value;
		if (!current?.items) return void (items.value = []);
		busy.value = true;
		try {
			const loaded = await current.items();
			if (level.value === current) items.value = loaded;
		} catch (error) {
			setNote(getErrorMessage(error, "Could not load this list"), "error");
		} finally {
			busy.value = false;
		}
	}

	async function choose(item: MenuItem) {
		await follow(() => item.run());
	}

	async function submit(value: string) {
		const input = level.value?.input;
		if (input) await follow(() => input.submit(value));
	}

	async function follow(step: () => MenuStep | Promise<MenuStep>) {
		busy.value = true;
		try {
			const next = await step();
			if (next === "stay") await reload();
			else if (next === "back") await back();
			else if (next && "back" in next) await back(next.back);
			else if (next) await open(next);
			else close();
		} catch (error) {
			setNote(getErrorMessage(error, "That didn't work"), "error");
		} finally {
			busy.value = false;
		}
	}

	function setNote(text: string, tone: NoteTone = "info") {
		note.value = text;
		noteTone.value = tone;
	}

	/** Composer keys while the menu is open. Returns true when the menu took the key. */
	function onKeydown(event: KeyboardEvent) {
		if (!isOpen.value) return false;
		const count = visibleItems.value.length;
		if ((event.key === "ArrowDown" || event.key === "ArrowUp") && count) {
			activeIndex.value = (activeIndex.value + (event.key === "ArrowDown" ? 1 : -1) + count) % count;
		} else if (event.key === "Enter" || event.key === "Tab") {
			if (event.shiftKey) return false;
			const item = visibleItems.value[activeIndex.value];
			if (item) choose(item);
		} else if (event.key === "Escape") {
			if (level.value) back();
			else dismissed.value = true;
		} else if (event.key === "Backspace" && level.value && !prompt.value) {
			back();
		} else {
			return false;
		}
		event.preventDefault();
		// the canvas listens for Escape and Backspace too, and would act on the selection
		event.stopPropagation();
		return true;
	}

	const menu = {
		stack,
		root,
		level,
		atRoot,
		visibleItems,
		note,
		noteTone,
		busy,
		activeIndex,
		isOpen,
		open,
		toggle,
		replace,
		back,
		close,
		dismiss,
		reload,
		choose,
		submit,
		setNote,
		onKeydown,
	};
	return menu;
}

type TypedCommand = { name: string; arg: string; hasArg: boolean };

function parseSlash(text: string): TypedCommand | null {
	const match = /^\/([\w-]*)(\s+([^\n]*))?$/.exec(text);
	if (!match) return null;
	return { name: match[1].toLowerCase(), arg: (match[3] || "").trim(), hasArg: match[2] !== undefined };
}

function commandItems({ name, arg, hasArg }: TypedCommand): MenuItem[] {
	// once an argument follows, only the exact command it belongs to still applies
	return slashCommands.visible.value
		.filter((c) => [c.name, ...(c.aliases || [])].some((n) => (hasArg ? n === name : n.startsWith(name))))
		.map((c) => ({
			key: c.name,
			label: `/${c.name}`,
			description: c.description,
			icon: c.icon,
			submenu: c.submenu,
			run: () => c.run(arg),
		}));
}

function filterItems(items: MenuItem[], query: string): MenuItem[] {
	const needle = query.trim().toLowerCase();
	if (!needle) return items;
	return items.filter(
		(item) =>
			item.pinned ||
			`${item.label} ${item.description ?? ""} ${item.group ?? ""}`.toLowerCase().includes(needle),
	);
}
