import { describe, expect, it } from "vitest";

import { modelLab, shortModelLabels } from "@/components/ai/modelLabel";

const group = (...labels: string[]) => ({
	models: labels.map((label) => ({ name: label.toLowerCase().replace(/\s+/g, "-"), label })),
});

describe("shortModelLabels", () => {
	it("drops the first word a provider's models share", () => {
		const labels = shortModelLabels([group("Claude Opus 5.5", "Claude Sonnet 5.5")] as any);
		expect([...labels.values()]).toEqual(["Opus 5.5", "Sonnet 5.5"]);
	});

	it("keeps the names of models from another lab in the same group", () => {
		const labels = shortModelLabels([group("Claude Opus 5.5", "Claude Sonnet 5.5", "GPT-6.1 Sol")] as any);
		expect([...labels.values()]).toEqual(["Opus 5.5", "Sonnet 5.5", "GPT-6.1 Sol"]);
	});

	it("keeps a lone model's whole name", () => {
		const labels = shortModelLabels([group("Claude Opus 5.5", "GPT-6.1 Sol")] as any);
		expect([...labels.values()]).toEqual(["Claude Opus 5.5", "GPT-6.1 Sol"]);
	});

	it("keeps a first word that carries the version", () => {
		const labels = shortModelLabels([group("Claude Opus 5.6", "GPT-6.1 Sol", "GPT-6.1 Terra")] as any);
		expect([...labels.values()]).toEqual(["Claude Opus 5.6", "GPT-6.1 Sol", "GPT-6.1 Terra"]);
	});

	it("keeps a maker's name followed by a version", () => {
		const labels = shortModelLabels([group("Gemini 3.8 Flash", "Gemini 3.1 Pro", "Gemini Ultra")] as any);
		expect([...labels.values()]).toEqual(["Gemini 3.8 Flash", "Gemini 3.1 Pro", "Gemini Ultra"]);
	});

	it("never empties a one-word label", () => {
		const labels = shortModelLabels([group("Claude", "Claude Opus 5.5")] as any);
		expect([...labels.values()]).toEqual(["Claude", "Claude Opus 5.5"]);
	});
});

describe("modelLab", () => {
	it("is the first part of a model's name", () => {
		expect(["Claude Opus 5.6", "GPT-6.1 Terra", "Gemini 3.8 Flash", "o3"].map(modelLab)).toEqual([
			"claude",
			"gpt",
			"gemini",
			"o3",
		]);
	});
});
