import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { decide, LOST_TURN_GRACE_MS, runTurnCheck, stopsChecking, type TurnCheck } from "./turnCheck";
import type { TurnStatus } from "./types";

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

describe("a check as the chat runs it", () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

	const chat = (...answers: (TurnStatus | null)[]) => {
		const state = { ends: 0, submitting: true, current: true };
		const ask = vi.fn(async () => answers.shift() ?? null);
		const check = {
			ask,
			ends: () => state.ends,
			submitting: () => state.submitting,
			current: () => state.current,
		};
		return { state, ask, check };
	};
	const idle: TurnStatus = { state: "idle", steps: [] };
	const running: TurnStatus = { state: "running", steps: [{ id: 0, kind: "tool", status: "done" }] };

	it("finishes a turn the server still calls over once the grace has passed", async () => {
		const { ask, check } = chat(idle, idle);
		const result = runTurnCheck("silence", check);

		await vi.advanceTimersByTimeAsync(LOST_TURN_GRACE_MS - 1);
		expect(ask).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(1);

		expect(await result).toEqual({ action: "finish-lost", turn: idle });
		expect(ask).toHaveBeenCalledTimes(2);
	});

	it("leaves the turn to its end event when that lands within the grace", async () => {
		const { state, ask, check } = chat(idle, idle);
		const result = runTurnCheck("visible", check);
		await vi.advanceTimersByTimeAsync(1000);
		state.ends++;
		await vi.advanceTimersByTimeAsync(LOST_TURN_GRACE_MS);

		expect((await result).action).toBe("none");
		expect(ask).toHaveBeenCalledTimes(1);
	});

	it("follows a turn queued during the grace instead of finishing it", async () => {
		const { check } = chat(idle, running);
		const result = runTurnCheck("silence", check);
		await vi.advanceTimersByTimeAsync(LOST_TURN_GRACE_MS);

		expect(await result).toEqual({ action: "seed-steps", turn: running });
	});

	it("drops the check when the chat moves on during the grace", async () => {
		const { state, ask, check } = chat(idle, idle);
		const result = runTurnCheck("reconnect", check);
		await vi.advanceTimersByTimeAsync(1000);
		state.current = false;
		await vi.advanceTimersByTimeAsync(LOST_TURN_GRACE_MS);

		expect((await result).action).toBe("none");
		expect(ask).toHaveBeenCalledTimes(1);
	});

	it("acts on a running turn at once, and on no answer not at all", async () => {
		expect(await runTurnCheck("reconnect", chat(running).check)).toEqual({
			action: "reload-canvas",
			turn: running,
		});
		expect(await runTurnCheck("silence", chat(null).check)).toEqual({ action: "none", turn: null });
	});
});
