import type { CloneLook, SiteClone } from "@/composables/useSiteClone";

/**
 * frappe.page: a site created to copy a website opens with the copy starting. The site keeps the address for its owner
 * and names it in their editor boot (fp.start.clone). Onboarding takes it (frappe_page.tenant.start.take_clone), which
 * starts the copy once, in one tab, and answers how that went; this says where the editor goes next.
 */

/** take_clone's answer. */
export type TakeClone =
	/** this tab started it, or an earlier start already had: `clone` is its view */
	| { outcome: "started"; clone: SiteClone | null }
	/** another tab of the user's is starting it */
	| { outcome: "elsewhere" }
	/** its last start failed, and the user decides what next */
	| { outcome: "failed"; message: string; url: string; look: CloneLook }
	/** there is nothing to copy (any more) */
	| { outcome: "none" };

export type CloneNext =
	| { step: "clone-progress"; clone: SiteClone }
	/** the copy may be starting where this tab can't see it: wait for its view */
	| { step: "clone-waiting" }
	/** the failed start, offered again with its message */
	| { step: "clone-look"; error: string; url: string; look: CloneLook }
	/** onboarding as usual */
	| { step: "survey" };

const LOOKS: CloneLook[] = ["clean_up", "as_is", "redesign"];

/** Where the editor goes after take_clone answered. */
export function takeOutcome(answer: TakeClone): CloneNext {
	if (answer?.outcome === "started")
		return answer.clone ? { step: "clone-progress", clone: answer.clone } : { step: "clone-waiting" };
	if (answer?.outcome === "elsewhere") return { step: "clone-waiting" };
	if (answer?.outcome === "failed")
		return { step: "clone-look", error: answer.message, url: answer.url, look: asLook(answer.look) };
	return { step: "survey" };
}

/**
 * take_clone through `take` for the copy of `source`, and where the editor goes next. A request the server refused
 * ended the start, which the user can try again. One whose answer was lost (a 504 while the server goes on, a lost
 * connection) may still have started the copy, so the editor waits for it rather than say it failed.
 */
export async function takeClone(
	take: () => Promise<TakeClone>,
	source: { url: string; look: CloneLook },
): Promise<CloneNext> {
	try {
		return takeOutcome(await take());
	} catch (error) {
		if (!answered(error)) return { step: "clone-waiting" };
		return { step: "clone-look", error: refusal(error), url: source.url, look: source.look };
	}
}

const GATEWAY = new Set([502, 503, 504]);

/**
 * Whether the server itself answered a request with an error (frappe-ui's call() then names its exc_type): the request
 * ended there. A gateway's 502 to 504, a lost connection or an aborted request say nothing of how it went.
 */
export function answered(error: unknown): boolean {
	const { exc_type, status } = (error ?? {}) as { exc_type?: unknown; status?: number };
	return typeof exc_type === "string" && !GATEWAY.has(status ?? 0);
}

/** The server's reason for an error it answered with, or "" when it gave none worth showing (an uncaught 500). */
export function refusal(error: unknown): string {
	const { status, messages } = (error ?? {}) as { status?: number; messages?: unknown[] };
	if (!answered(error) || (status ?? 500) >= 500) return "";
	return typeof messages?.[0] === "string" ? messages[0] : "";
}

/** Whether the editor stops offering the site's start (forgetStart): only a failed one is still the user's to settle. */
export function forgetsStart(next: CloneNext): boolean {
	return next.step !== "clone-look";
}

/** `look` when it is one, else the default. */
export function asLook(look?: string | null): CloneLook {
	return LOOKS.find((known) => known === look) ?? "clean_up";
}
