import { onLongPress, useEventListener } from "@vueuse/core";

// iOS sends no contextmenu for a long press, so a held finger sends one, for every menu in the editor.
// Android's own touch contextmenu is dropped, so a menu opens once
export function useTouchContextMenu() {
	onLongPress(document.body, sendContextMenu, { delay: 500 });
	useEventListener(document, "contextmenu", dropNativeTouchMenu, { capture: true });
}

function sendContextMenu(e: PointerEvent) {
	if (e.pointerType !== "touch") return;
	const { clientX, clientY } = e;
	e.target?.dispatchEvent(
		new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX, clientY }),
	);
}

function dropNativeTouchMenu(e: MouseEvent) {
	if ((e as PointerEvent).pointerType !== "touch") return;
	e.preventDefault();
	e.stopPropagation();
}
