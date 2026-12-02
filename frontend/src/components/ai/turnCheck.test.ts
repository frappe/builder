import { describe, expect, it } from "vitest";
import { decide, LOST_TURN_GRACE_MS, stopsChecking, type TurnCheck } from "./turnCheck";

const check = (overrides: Partial<TurnCheck>): TurnCheck => ({
	state: "running",
	reason: "silence",
	submitting: true,
	sawTerminalSince: false,
	waitedMs: 0,
	...overrides,
});

describe("a turn the server says is over", () => {
	it("is finished in the chat only once the grace has passed without its end event", () => {
		expect(decide(check({ state: "idle" }))).toBe("wait");
		expect(decide(check({ state: "idle", waitedMs: LOST_TURN_GRACE_MS - 1 }))).toBe("wait");
		expect(decide(check({ state: "idle", waitedMs: LOST_TURN_GRACE_MS }))).toBe("finish-lost");
	});

	it("is left to its end event when that lands within the grace", () => {
		const landed = check({ state: "idle", waitedMs: LOST_TURN_GRACE_MS, sawTerminalSince: true });
		expect(decide(landed)).toBe("none");
	});

	it("means nothing to a chat that no longer waits on it", () => {
		expect(decide(check({ state: "idle", waitedMs: LOST_TURN_GRACE_MS, submitting: false }))).toBe("none");
	});
});

describe("a turn that goes on", () => {
	it("reloads the canvas after a reconnect, whose ops may have been missed", () => {
		expect(decide(check({ reason: "reconnect" }))).toBe("reload-canvas");
	});

	it("only shows its steps when the tab came back or it went quiet", () => {
		expect(decide(check({ reason: "visible" }))).toBe("seed-steps");
		expect(decide(check({ reason: "silence" }))).toBe("seed-steps");
	});

	it("counts as running while it is queued", () => {
		expect(decide(check({ state: "queued", reason: "reconnect" }))).toBe("reload-canvas");
		expect(decide(check({ state: "queued", reason: "visible" }))).toBe("seed-steps");
	});
});

describe("when the chat stops asking", () => {
	it("stops for a server without turn_status, or a chat that isn't the user's", () => {
		expect(stopsChecking({ status: 404 })).toBe(true);
		expect(stopsChecking({ status: 417, messages: ["Method not found"] })).toBe(true);
		expect(stopsChecking({ status: 403 })).toBe(true);
	});

	it("asks again after a network error or a restarting bench", () => {
		expect(stopsChecking({ status: 502 })).toBe(false);
		expect(stopsChecking(new TypeError("Failed to fetch"))).toBe(false);
		expect(stopsChecking(null)).toBe(false);
	});
});
