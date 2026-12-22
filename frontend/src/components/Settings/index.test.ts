import { afterEach, describe, expect, it, vi } from "vitest";

// the registry calls __() at import time, which reads window
vi.hoisted(() => vi.stubGlobal("window", {}));

import { settingsItems } from "./index";

describe("settings registry", () => {
	// prefetchBuilderSettings warms the panes through load, so a pane without one
	// silently keeps its chunk miss on first open
	it("gives every pane a loader", () => {
		const items = settingsItems.all.value;

		expect(items.length).toBeGreaterThan(0);
		items.forEach((item) => expect(typeof item.load).toBe("function"));
	});

	it("builds a component from the loader", () => {
		settingsItems.all.value.forEach((item) => expect(item.component).toBeTruthy());
	});

	// the analytics panes share the largest chunk we ship, so the idle prefetch skips them
	it("keeps the analytics panes out of the prefetch", () => {
		const skipped = settingsItems.all.value.filter((item) => item.preload === false);

		expect(skipped.map((item) => item.name)).toEqual(["page_analytics", "global_analytics"]);
	});
});

describe("the AI Agents pane", () => {
	const isShown = async (fp?: object) => {
		vi.resetModules();
		vi.stubGlobal("window", { fp });
		const { settingsItems } = await import("./index");
		return settingsItems.visible.value.some((item) => item.name === "global_agents");
	};

	afterEach(() => void vi.stubGlobal("window", {}));

	it("shows on a site of its own", async () => {
		expect(await isShown()).toBe(true);
	});

	it("shows on frappe.page only when the app host has an MCP server", async () => {
		expect(await isShown({ mount: "/bakery" })).toBe(false);
		expect(await isShown({ mount: "/bakery", mcp_url: "https://frappe.page/mcp" })).toBe(true);
		expect(await isShown({ isolate: 1 })).toBe(false);
	});
});
