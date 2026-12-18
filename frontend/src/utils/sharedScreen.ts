/**
 * What the user's screen shows (builder.ai.screen). Bob's chat sends it with each message. Agents
 * outside Builder, such as Claude Code, read the copy the tab keeps on the server: their messages
 * never pass through Builder, so the tab sends its screen each time it changes, and when it gets
 * the focus.
 */
import type Block from "@/block";
import { PLUGIN_KEY } from "@/utils/createRegistry";
import { useDebounceFn } from "@vueuse/core";
import { call } from "frappe-ui";
import {
	type ComponentInternalInstance,
	computed,
	getCurrentInstance,
	inject,
	onActivated,
	onDeactivated,
	onScopeDispose,
	shallowRef,
	watch,
} from "vue";

type ScreenContext = () => Record<string, unknown>;
type View = { home: () => string; screenContext: ScreenContext; depth: number };

// the views on screen: the innermost, such as a plugin's view in the dashboard, tells it
const views = shallowRef<View[]>([]);
const innermost = computed(() =>
	views.value.reduce<View | null>((inner, view) => (inner && inner.depth > view.depth ? inner : view), null),
);
const screen = computed(() => {
	const view = innermost.value;
	return view ? JSON.stringify({ screen_context: { home: view.home(), ...view.screenContext() } }) : "";
});
/** The home of the view on screen, where Bob's next turn runs. Empty when no view tells it. */
export const screenHome = computed(() => innermost.value?.home() ?? "");
let sent = "";
let isStarted = false;

function send(again = false) {
	if (!screen.value || (screen.value === sent && !again)) return;
	sent = screen.value;
	call("builder.ai.screen.share_screen", JSON.parse(sent)).catch((error: unknown) =>
		console.warn("[builder] the screen was not shared", error),
	);
}

function start() {
	if (isStarted) return;
	isStarted = true;
	watch(
		screen,
		useDebounceFn(() => send(), 1000),
	);
	// of two open tabs, the one the user looked at last tells the screen
	window.addEventListener("focus", () => send(true));
}

/** The chat home of a view: a plugin's view, at one of its places, or the dashboard. */
export function chatHome(plugin: string | null, home?: string) {
	if (!plugin) return "dashboard";
	return home ? `${plugin}:${home}` : plugin;
}

/** The screen context Bob's chat sends from a chat home: the home, and what the screen shows there. */
export function getScreenContext(home: string) {
	const view = innermost.value;
	return { home, ...(view?.home() === home ? view.screenContext() : {}) };
}

export function blockLabel(block: Block) {
	return block.getBlockDescription?.() || block.blockName || block.element || "block";
}

function getDepth(instance: ComponentInternalInstance | null) {
	let depth = 0;
	for (let parent = instance?.parent; parent; parent = parent.parent) depth++;
	return depth;
}

/** Share what this view shows while it is on screen. A page the router keeps alive is off screen while inactive. */
export function shareScreen(home: () => string, screenContext: ScreenContext = () => ({})) {
	start();
	const view = { home, screenContext, depth: getDepth(getCurrentInstance()) };
	const hide = () => (views.value = views.value.filter((other) => other !== view));
	const show = () => (views.value = [...views.value.filter((other) => other !== view), view]);
	show();
	onActivated(show);
	onDeactivated(hide);
	onScopeDispose(hide);
}

/** For a plugin's view: share what it shows, with Bob's chat and with agents outside Builder. Its keys are
 * the screen_keys of the Bob workspace of the plugin's app: Builder refuses any other. */
export function sharePluginScreen(screenContext: ScreenContext, home?: string) {
	const plugin = inject(PLUGIN_KEY, null);
	shareScreen(() => chatHome(plugin, home), screenContext);
}
