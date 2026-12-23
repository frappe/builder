import { describe, expect, it } from "vitest";
import { parseGradient, stringifyGradient } from "./gradientUtils";

describe("parseGradient", () => {
	it.each(["0.25turn", "1rad", "100grad"])("keeps a %s angle out of the color stops", (angle) => {
		const gradient = parseGradient(`linear-gradient(${angle}, red, blue)`)!;
		expect(gradient.angle).toBe(angle);
		expect(stringifyGradient(gradient)).toBe(`linear-gradient(${angle}, red 0%, blue 100%)`);
	});
});
