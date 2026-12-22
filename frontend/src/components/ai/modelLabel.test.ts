import { describe, expect, it } from "vitest";

import { shortModelLabels } from "@/components/ai/modelLabel";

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

	it("never empties a one-word label", () => {
		const labels = shortModelLabels([group("Claude", "Claude Opus 5.5")] as any);
		expect([...labels.values()]).toEqual(["Claude", "Claude Opus 5.5"]);
	});
});
