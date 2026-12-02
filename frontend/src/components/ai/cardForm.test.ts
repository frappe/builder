import { describe, expect, it } from "vitest";
import type { UIElement } from "./cardAnswers";
import {
	choiceMode,
	hasCollected,
	interactiveAtoms,
	multiHint,
	needsDefaultSubmit,
	submitsOnTap,
} from "./cardForm";

const options = [{ label: "A" }, { label: "B" }];
const single: UIElement = { kind: "choices", options };
const multi: UIElement = { kind: "choices", multi: true, options };
const input: UIElement = { kind: "input", label: "Name" };
const upload: UIElement = { kind: "upload", label: "Logo" };
const actions: UIElement = { kind: "actions", buttons: [{ label: "Build it" }] };
const text: UIElement = { kind: "text", text: "Pick a look" };

const nothing = () => ({ selections: {}, inputs: {}, uploads: {}, colorSlots: {} });

describe("which atoms the user can act on", () => {
	it("leaves out a choices group with no options and an actions row with no buttons", () => {
		const empty = [{ kind: "choices", options: [] }, { kind: "actions", buttons: [] }, text];
		expect(interactiveAtoms(empty)).toEqual([]);
		expect(interactiveAtoms([text, single, input])).toEqual([single, input]);
	});
});

describe("how a choices group takes a tap", () => {
	it("answers the card at once when it is the card's only question", () => {
		expect(submitsOnTap([text, single])).toBe(true);
		expect(choiceMode([text, single], single)).toBe("tap");
	});

	it("records one pick when the card asks more, or has its own buttons", () => {
		expect(choiceMode([single, input], single)).toBe("pick");
		expect(choiceMode([single, actions], single)).toBe("pick");
		// an "or upload your own" beneath the photos makes the tap a pick too
		expect(choiceMode([single, upload], single)).toBe("pick");
	});

	it("still answers on tap when the model's actions row is empty", () => {
		expect(choiceMode([single, { kind: "actions", buttons: [] }], single)).toBe("tap");
	});

	it("toggles any number when multi, even as the only question", () => {
		expect(submitsOnTap([multi])).toBe(false);
		expect(choiceMode([multi], multi)).toBe("multi");
	});
});

describe("when the card brings its own submit button", () => {
	it("does when multi picks have no actions row to send them", () => {
		expect(needsDefaultSubmit([text, multi])).toBe(true);
	});

	it("does for a form, or an upload, the model left buttons off", () => {
		expect(needsDefaultSubmit([single, input])).toBe(true);
		expect(needsDefaultSubmit([text, upload])).toBe(true);
		expect(needsDefaultSubmit([input, { kind: "actions", buttons: [] }])).toBe(true);
	});

	it("doesn't when the model gave the card an actions row", () => {
		expect(needsDefaultSubmit([multi, actions])).toBe(false);
		expect(needsDefaultSubmit([input, upload, actions])).toBe(false);
	});

	it("doesn't when a tap already answers, or there is nothing to answer", () => {
		expect(needsDefaultSubmit([text, single])).toBe(false);
		expect(needsDefaultSubmit([text, { kind: "list", items: ["a"] }])).toBe(false);
	});
});

describe("whether there is anything to send", () => {
	it("is nothing until something is picked, typed, uploaded or coloured", () => {
		expect(hasCollected(nothing())).toBe(false);
		expect(hasCollected({ ...nothing(), selections: { 0: new Set<number>() }, inputs: { 1: "  " } })).toBe(
			false,
		);
		expect(hasCollected({ ...nothing(), uploads: { 2: null } })).toBe(false);
	});

	it("is something once any answer is in", () => {
		expect(hasCollected({ ...nothing(), selections: { 0: new Set([1]) } })).toBe(true);
		expect(hasCollected({ ...nothing(), inputs: { 1: "Acme" } })).toBe(true);
		expect(hasCollected({ ...nothing(), uploads: { 2: { url: "/files/a.png" } } })).toBe(true);
		expect(hasCollected({ ...nothing(), colorSlots: { 3: { 0: "#C4552D" } } })).toBe(true);
	});
});

describe("the hint beside a multi-select question", () => {
	it("says several can be picked, and how many are", () => {
		expect(multiHint(0)).toBe("Pick any");
		expect(multiHint(2)).toBe("Pick any · 2 selected");
	});
});
