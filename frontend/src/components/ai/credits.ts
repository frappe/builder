/** The site's AI credits, when its host meters the AI that comes with it in credits (frappe.page): what
 * builder.ai.api.get_site_ai_allowance reports, the turn's `ai_chat_credits` events, and how the composer's
 * ring draws them. A host without credits sends neither, and the ring stays away. */

/** builder.ai.api.get_site_ai_allowance: today's allowance, with `credits` only from a host that counts them. */
export type SiteAllowance = {
	percent_left: number;
	resets_at?: string;
	resets_in: string;
	tokens_used?: number;
	credits?: { left: number; total: number };
};

/** One `ai_chat_credits` event: the turn's tally so far, and the day's credits when the host gave them. */
export type CreditsEvent = {
	session_id?: string;
	used?: number;
	held?: number;
	left?: number | null;
	total?: number | null;
};

/** What the ring shows: the day's `left` of `total`, and the running (or last) turn's `used` and `held`.
 * `left` already excludes what is held: the host takes a reservation off the day as the call starts. */
export type SiteCredits = { left: number; total: number; used: number; held: number };

/** ok, low (under a tenth left: amber, with the count) or out (none: red, and sending stops). */
export type CreditsTone = "ok" | "low" | "out";

export const LOW_FRACTION = 0.1;
// a reservation too small to see still has to show that something is held, past the left arc's round cap
const MIN_HELD_ARC = 4;

/** "<0.1", one decimal under 10 ("6.4", "6"), whole numbers above. */
export function formatCredits(value: number): string {
	if (!(value > 0)) return "0";
	if (value < 0.1) return "<0.1";
	const tenths = Math.round(value * 10) / 10;
	if (tenths < 10) return String(tenths);
	return String(Math.round(value));
}

/** "1 credit", "6.4 credits". */
export function creditsCount(value: number): string {
	const shown = formatCredits(value);
	return `${shown} ${shown === "1" ? "credit" : "credits"}`;
}

/** A model's price next to Opus 5.5, as the picker and the popover show it: "1×", "0.5×". */
export function formatRate(rate: number | null | undefined): string | undefined {
	if (typeof rate !== "number" || !Number.isFinite(rate) || rate <= 0) return undefined;
	return `${Number(rate.toFixed(2))}×`;
}

export function creditsTone({ left, total }: Pick<SiteCredits, "left" | "total">): CreditsTone {
	if (left <= 0 || total <= 0) return "out";
	return left / total < LOW_FRACTION ? "low" : "ok";
}

/** The allowance's credits, keeping the turn's tally; null when the host doesn't count credits. */
export function withAllowance(
	state: SiteCredits | null,
	allowance: SiteAllowance | null,
): SiteCredits | null {
	const credits = allowance?.credits;
	if (!credits || !isNumber(credits.left) || !isNumber(credits.total)) return null;
	return { used: 0, held: 0, ...state, left: credits.left, total: credits.total };
}

/** Fold in one `ai_chat_credits` event. Any chat's event carries the day's credits; only this chat's
 * (`own`) carries the turn on show. */
export function applyCreditsEvent(
	state: SiteCredits | null,
	event: CreditsEvent,
	own: boolean,
): SiteCredits | null {
	const day = isNumber(event.left) && isNumber(event.total) ? { left: event.left, total: event.total } : null;
	if (!state && !day) return null;
	const next: SiteCredits = { used: 0, held: 0, ...state, ...day } as SiteCredits;
	if (own) {
		if (isNumber(event.used)) next.used = event.used;
		if (isNumber(event.held)) next.held = event.held;
	}
	return next;
}

/** A new turn counts from nothing. */
export function turnStarted(state: SiteCredits | null): SiteCredits | null {
	return state && { ...state, used: 0, held: 0 };
}

/** A turn that ended holds nothing: each call gave back what it didn't use as it settled. */
export function turnEnded(state: SiteCredits | null): SiteCredits | null {
	return state && { ...state, held: 0 };
}

/** The ring, clockwise from the top: what is left, then what this turn holds pulsing at its end. Lengths
 * along a circle of `radius`, for stroke-dasharray. */
export function ringArcs({ left, total, held }: SiteCredits, radius: number) {
	const circumference = 2 * Math.PI * radius;
	const leftLength = fraction(left, total) * circumference;
	const room = circumference - leftLength;
	const heldLength =
		held > 0 ? Math.min(Math.max(fraction(held, total) * circumference, MIN_HELD_ARC), room) : 0;
	return { circumference, left: leftLength, held: { start: leftLength, length: heldLength } };
}

/** The popover's meter, as percentages of the day: used so far, then held by this turn; the rest is left. */
export function meterParts({ left, total, held }: SiteCredits): { used: number; held: number } {
	if (total <= 0) return { used: 100, held: 0 };
	const heldPart = fraction(held, total) * 100;
	const usedPart = fraction(total - left - held, total) * 100;
	return { used: usedPart, held: Math.min(heldPart, 100 - usedPart) };
}

/** "in 5 h", "in 40 min", from the allowance's resets_at; the host's own words when that is missing. */
export function renewsIn(allowance: Pick<SiteAllowance, "resets_at" | "resets_in"> | null, now = Date.now()) {
	const at = allowance?.resets_at ? Date.parse(allowance.resets_at) : NaN;
	if (Number.isNaN(at)) return allowance?.resets_in || "";
	const minutes = Math.max(1, Math.ceil((at - now) / 60000));
	if (minutes < 60) return `in ${minutes} min`;
	return `in ${Math.round(minutes / 60)} h`;
}

function fraction(part: number, whole: number): number {
	if (!(whole > 0)) return 0;
	return Math.min(Math.max(part / whole, 0), 1);
}

function isNumber(value: unknown): value is number {
	return typeof value === "number" && Number.isFinite(value);
}
