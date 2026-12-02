import type { TurnState, TurnStatus } from "./types";

/** Why the chat asks turn_status: its socket reconnected, its tab came back, or the turn went quiet.
 * Each is a moment it may have missed the turn's events. */
export type TurnCheckReason = "reconnect" | "visible" | "silence";

/** What a turn_status answer means for the chat:
 * - none: the chat no longer waits on the turn, or an end event already landed
 * - wait: the server says the turn is over; ask again once LOST_TURN_GRACE_MS have passed (runTurnCheck)
 * - seed-steps: the turn goes on; show the steps the server has
 * - reload-canvas: seed the steps and reload the canvas too, whose ops went out while the socket was down
 * - finish-lost: the turn ended unseen; close it and load the chat and the canvas as they are now */
export type TurnAction = "none" | "wait" | "seed-steps" | "reload-canvas" | "finish-lost";

// HTTP can beat the socket: the turn's end event may still be on its way when turn_status says idle
export const LOST_TURN_GRACE_MS = 3000;
// a running turn that has sent nothing for this long is asked about
export const TURN_SILENCE_MS = 20000;

export interface TurnCheck {
	state: TurnState;
	reason: TurnCheckReason;
	/** the chat still shows the turn as running */
	submitting: boolean;
	/** an end event (complete, error, clarify) reached the chat since it asked */
	sawTerminalSince: boolean;
	/** how long ago turn_status answered */
	waitedMs: number;
}

export function decide(check: TurnCheck): TurnAction {
	if (!check.submitting || check.sawTerminalSince) return "none";
	if (check.state === "idle") return check.waitedMs >= LOST_TURN_GRACE_MS ? "finish-lost" : "wait";
	// a queued turn counts as running: the chat shows it the same way
	return check.reason === "reconnect" ? "reload-canvas" : "seed-steps";
}

/** turn_status can't answer for this session and won't: a server from before it (a missing method
 * is a 404, or a 417 from Frappe's "Method not found") or a chat that isn't the user's. A network
 * error or a restarting bench may answer next time. */
export function stopsChecking(error: unknown): boolean {
	const status = typeof error === "object" && error && "status" in error ? error.status : undefined;
	return status === 403 || status === 404 || status === 417;
}

/** What runTurnCheck needs of the chat. */
export interface TurnCheckChat {
	/** turn_status for the chat's session; null when it gave no answer */
	ask: () => Promise<TurnStatus | null>;
	/** how many end events the chat has taken */
	ends: () => number;
	/** the chat still shows the turn as running */
	submitting: () => boolean;
	/** still the chat, page and turn that asked */
	current: () => boolean;
}

/** Ask where the turn is and decide what the chat does about it. A turn the server says is over is
 * asked about again after LOST_TURN_GRACE_MS, unless its end event lands meanwhile: the event may
 * still have been on its way, and a send may have queued a new turn since. */
export async function runTurnCheck(
	reason: TurnCheckReason,
	chat: TurnCheckChat,
): Promise<{ action: TurnAction; turn: TurnStatus | null }> {
	const ends = chat.ends();
	const over = () => !chat.current() || !chat.submitting() || chat.ends() !== ends;
	let waitedMs = 0;
	for (;;) {
		const turn = await chat.ask();
		if (!turn || !chat.current()) return { action: "none", turn: null };
		const sawTerminalSince = chat.ends() !== ends;
		const action = decide({
			state: turn.state,
			reason,
			submitting: chat.submitting(),
			sawTerminalSince,
			waitedMs,
		});
		if (action !== "wait") return { action, turn };
		await new Promise((resolve) => setTimeout(resolve, LOST_TURN_GRACE_MS));
		if (over()) return { action: "none", turn: null };
		waitedMs = LOST_TURN_GRACE_MS;
	}
}
