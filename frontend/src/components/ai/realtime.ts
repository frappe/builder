/** The unified `ai_chat_*` realtime event family. Each event name is suffixed with the
 * chat's home, such as "page:<id>" or "dashboard" (see builder/ai/agent/events.py). */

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
	/** An agent working through the MCP connector wrote the page: hold the
	 * editor's own edits for `seconds` (0 ends the hold). */
	onAgent?: Handler;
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
	if (h.onAgent) map.ai_chat_agent = h.onAgent;
	return map;
}

const eventName = (base: string, pageId: string) => (pageId ? `${base}_${pageId}` : base);

export function attachAIChatListeners(realtime: Realtime, pageId: string, handlers: AIChatHandlers) {
	const map = listenerMap(handlers);
	Object.entries(map).forEach(([base, handler]) => realtime.on(eventName(base, pageId), handler));
}

export function detachAIChatListeners(realtime: Realtime, pageId: string, handlers: AIChatHandlers) {
	const map = listenerMap(handlers);
	Object.entries(map).forEach(([base, handler]) => realtime.off(eventName(base, pageId), handler));
}
