/** How an agent card (`present_ui`) behaves as a form: which atoms the user can
 * act on, how a choices group takes a tap, and when the card has to bring its
 * own submit button because the model left one off. */

import { INTERACTIVE_KINDS, type UIElement } from "./cardAnswers";

/** `tap` answers the whole card at once; `pick` records one option (a radio in
 * a bigger form); `multi` toggles any number of them (checkboxes). */
export type ChoiceMode = "tap" | "pick" | "multi";

/** What the card has collected so far, keyed by element index. */
export interface Collected {
	selections: Record<number, Set<number>>;
	inputs: Record<number, string>;
	uploads: Record<number, unknown>;
	colorSlots: Record<number, Record<number, string>>;
}

/** Atoms the user can act on. A choices group with no options, or an actions
 * row with no buttons, renders nothing tappable: counting it would hide the
 * card's fallback button and dead-end the card. */
export function interactiveAtoms(elements: UIElement[]): UIElement[] {
	return elements.filter((el) => INTERACTIVE_KINDS.has(el.kind) && rendersSomething(el));
}

/** A card that is ONE single-select question: tapping an option IS the answer.
 * In a bigger form a tap is just a pick, and a button sends everything. */
export function submitsOnTap(elements: UIElement[]): boolean {
	const atoms = interactiveAtoms(elements);
	return atoms.length === 1 && atoms[0].kind === "choices" && !atoms[0].multi;
}

export function choiceMode(elements: UIElement[], el: UIElement): ChoiceMode {
	if (el.multi) return "multi";
	return submitsOnTap(elements) ? "tap" : "pick";
}

/** Whether the card needs a submit button of its own: it collects answers
 * (anything but a lone tap-to-answer question) and has no actions row to send
 * them with. The prompt asks the model for one, but the card can't rely on it. */
export function needsDefaultSubmit(elements: UIElement[]): boolean {
	const atoms = interactiveAtoms(elements);
	if (atoms.some((el) => el.kind === "actions")) return false;
	return atoms.length > 0 && !submitsOnTap(elements);
}

/** Whether anything was picked, typed, uploaded or coloured. A preset colour
 * counts: it is a real answer the user can send as it is. */
export function hasCollected({ selections, inputs, uploads, colorSlots }: Collected): boolean {
	return (
		Object.values(selections).some((picked) => picked.size > 0) ||
		Object.values(inputs).some((text) => !!text?.trim()) ||
		Object.values(uploads).some(Boolean) ||
		Object.values(colorSlots).some((slots) => Object.keys(slots).length > 0)
	);
}

/** The line beside a multi-select question: it says several can be picked,
 * and how many are. */
export function multiHint(count: number): string {
	return count ? `Pick any · ${count} selected` : "Pick any";
}

function rendersSomething(el: UIElement): boolean {
	if (el.kind === "choices") return !!el.options?.length;
	if (el.kind === "actions") return !!el.buttons?.length;
	return true;
}
