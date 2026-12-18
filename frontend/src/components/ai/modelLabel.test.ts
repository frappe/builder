import { describe, expect, it } from "vitest";
import { shortModelLabel } from "./modelLabel";

describe("shortModelLabel", () => {
	it("drops Claude before a model it names alone", () => {
		expect(shortModelLabel("Claude Opus 5.5")).toBe("Opus 5.5");
		expect(shortModelLabel("Claude Sonnet 5.5")).toBe("Sonnet 5.5");
		expect(shortModelLabel("Claude Fable 5.2")).toBe("Fable 5.2");
	});

	it("drops a vendor in front", () => {
		expect(shortModelLabel("Anthropic: Claude Haiku 5.5")).toBe("Haiku 5.5");
		expect(shortModelLabel("OpenAI: GPT-5.6 Terra")).toBe("GPT-5.6 Terra");
	});

	it("leaves names that need their first word", () => {
		expect(shortModelLabel("Claude 3.5 Sonnet")).toBe("Claude 3.5 Sonnet");
		expect(shortModelLabel("Gemini 3 Pro")).toBe("Gemini 3 Pro");
		expect(shortModelLabel("Select model")).toBe("Select model");
	});
});
