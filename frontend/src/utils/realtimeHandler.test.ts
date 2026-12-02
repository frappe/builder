import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { socket } = vi.hoisted(() => {
	const listeners: Record<string, Array<(...args: any[]) => void>> = {};
	const socket = {
		active: false,
		connect: vi.fn(),
		on: (event: string, listener: (...args: any[]) => void) => (listeners[event] ||= []).push(listener),
		off: vi.fn(),
		emit: vi.fn(),
		fire: (event: string) => (listeners[event] || []).forEach((listener) => listener()),
		reset: () => Object.keys(listeners).forEach((event) => delete listeners[event]),
	};
	return { socket };
});

vi.mock("./socket", () => ({ createSocket: () => socket }));
vi.mock("./editorDemo", () => ({ editorDemo: null }));

import RealTimeHandler, { RECONNECT_DELAYS_MS } from "./realtimeHandler";

describe("the editor's socket", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		socket.reset();
		socket.connect.mockClear();
		socket.active = false;
	});
	afterEach(() => vi.useRealTimers());

	it("tries again, ever less often, after the server refused a reconnect", () => {
		new RealTimeHandler();
		const waits = [...RECONNECT_DELAYS_MS, 30000];
		for (const [tries, wait] of waits.entries()) {
			socket.fire("connect_error");
			vi.advanceTimersByTime(wait - 1);
			expect(socket.connect).toHaveBeenCalledTimes(tries);
			vi.advanceTimersByTime(1);
			expect(socket.connect).toHaveBeenCalledTimes(tries + 1);
		}

		// a connection that lands starts the waits over
		socket.fire("connect");
		socket.fire("connect_error");
		vi.advanceTimersByTime(RECONNECT_DELAYS_MS[0]);
		expect(socket.connect).toHaveBeenCalledTimes(waits.length + 1);
	});

	it("leaves a reconnect socket.io is still trying to itself", () => {
		new RealTimeHandler();
		socket.active = true;
		socket.fire("connect_error");
		vi.advanceTimersByTime(60000);

		expect(socket.connect).not.toHaveBeenCalled();
	});

	it("tells listeners of each connect, and which ones are reconnects", () => {
		const realtime = new RealTimeHandler();
		const heard: boolean[] = [];
		const listener = (reconnected: boolean) => heard.push(reconnected);
		realtime.onConnect(listener);

		socket.fire("connect");
		socket.fire("connect");
		realtime.offConnect(listener);
		socket.fire("connect");

		expect(heard).toEqual([false, true]);
	});
});
