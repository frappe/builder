import { describe, expect, it } from "vitest";
import { shortenNumber } from "./cssUtils";

describe("shortenNumber", () => {
	it("moves to the next unit when rounding reaches 1000", () => {
		expect(shortenNumber(999_950)).toBe("1.0M");
		expect(shortenNumber(999_999_999)).toBe("1.0B");
		expect(shortenNumber(999_949)).toBe("999.9k");
	});
});
