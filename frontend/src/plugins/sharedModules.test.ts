import { describe, expect, it } from "vitest";
import { SHARED_MODULES } from "../../plugin-sdk/vite.js";
import { HOST_MODULES } from "../../vite/hostModules.mjs";

describe("shared modules", () => {
	it("are the modules the editor's import map gives", () => {
		// a name the SDK keeps out of a plugin's bundle must resolve on the editor page
		expect([...SHARED_MODULES].sort()).toEqual(Object.keys(HOST_MODULES).sort());
	});

	it("include vue-router, so a plugin uses the editor's router", () => {
		expect(SHARED_MODULES).toContain("vue-router");
	});
});
