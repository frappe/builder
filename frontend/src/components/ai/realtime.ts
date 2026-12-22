/** The unified `ai_chat_*` realtime event family (see builder/ai/agent/events.py). A chat's
 * events have no suffix: every chat panel of the user hears them, and keeps those of its own
 * session. An event for the canvas is suffixed with the home of the page it changes, "page:<id>". */

type Handler = (data: any) => void;

export interface AIChatHandlers {
	onProgress: Handler;
	onStream: Handler;
	onToolBatch: Handler;
	onClarify: Handler;
	onComplete: Handler;
	onError: Handler;
	/** One entry of the turn's timeline ({id, kind, status, …}), upserted by id —
	 * what Bob thought about, ran, and said, in the order it happened. */
	onStep?: Handler;
	/** A server tool changed state the canvas loads once at editor start
	 * (theme variables, page data, page doc) — refetch the named resources. */
	onRefetch?: Handler;
	/** The running turn read a note the user sent while it worked. */
	onNote?: Handler;
	/** Bob opened a Builder screen or a Desk form on the user's screen (show_screen). */
	onShowScreen?: Handler;
	/** The turn's credits moved: {used, held} of the turn, and the day's {left, total} when the host counts credits. */
	onCredits?: Handler;
}

interface Realtime {
	on: (event: string, handler: Handler) => void;
	off: (event: string, handler: Handler) => void;
}

function listenerMap(h: AIChatHandlers): Record<string, Handler> {
	const map: Record<string, Handler> = {
		ai_chat_progress: h.onProgress,
		ai_chat_stream: h.onStream,
		ai_chat_tool_batch: h.onToolBatch,
		ai_chat_clarify: h.onClarify,
		ai_chat_complete: h.onComplete,
		ai_chat_error: h.onError,
	};
	if (h.onStep) map.ai_chat_step = h.onStep;
	if (h.onRefetch) map.ai_chat_refetch = h.onRefetch;
	if (h.onNote) map.ai_chat_note = h.onNote;
	if (h.onShowScreen) map.ai_chat_show_screen = h.onShowScreen;
	if (h.onCredits) map.ai_chat_credits = h.onCredits;
	return map;
}

/** The channel of a chat's own events. */
export const CHAT_CHANNEL = "";

const eventName = (base: string, channel: string) => (channel ? `${base}_${channel}` : base);

export function attachAIChatListeners(realtime: Realtime, channel: string, handlers: AIChatHandlers) {
	const map = listenerMap(handlers);
	Object.entries(map).forEach(([base, handler]) => realtime.on(eventName(base, channel), handler));
}

export function detachAIChatListeners(realtime: Realtime, channel: string, handlers: AIChatHandlers) {
	const map = listenerMap(handlers);
	Object.entries(map).forEach(([base, handler]) => realtime.off(eventName(base, channel), handler));
}
