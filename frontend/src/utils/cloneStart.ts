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
 * take_clone through `take`, and where the editor goes next. A request that threw (a 504 while the server goes on, a
 * lost connection) may still have started the copy, so the editor waits for it rather than say it failed.
 */
export async function takeClone(take: () => Promise<TakeClone>): Promise<CloneNext> {
	try {
		return takeOutcome(await take());
	} catch {
		return { step: "clone-waiting" };
	}
}

/** Whether the editor stops offering the site's start (forgetStart): only a failed one is still the user's to settle. */
export function forgetsStart(next: CloneNext): boolean {
	return next.step !== "clone-look";
}

/** `look` when it is one, else the default. */
export function asLook(look?: string | null): CloneLook {
	return LOOKS.find((known) => known === look) ?? "clean_up";
}
