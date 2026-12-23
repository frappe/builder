import { describe, expect, it } from "vitest";
import {
	type SiteCredits,
	applyCreditsEvent,
	creditsCount,
	creditsTone,
	formatCredits,
	formatRate,
	meterParts,
	renewsIn,
	ringArcs,
	turnEnded,
	turnStarted,
	withAllowance,
} from "./credits";

const day = (left: number, total = 500, used = 0, held = 0): SiteCredits => ({ left, total, used, held });
const C = 2 * Math.PI * 6;

describe("formatCredits", () => {
	it("shows tiny amounts as <0.1, never 0", () => {
		expect(formatCredits(0.04)).toBe("<0.1");
		expect(formatCredits(0.099)).toBe("<0.1");
	});

	it("gives one decimal under 10, without a trailing .0", () => {
		expect(formatCredits(0.1)).toBe("0.1");
		expect(formatCredits(6.37)).toBe("6.4");
		expect(formatCredits(6.02)).toBe("6");
		expect(formatCredits(9.94)).toBe("9.9");
	});

	it("rounds to whole credits from 10 up, including what rounds up to 10", () => {
		expect(formatCredits(9.96)).toBe("10");
		expect(formatCredits(12.4)).toBe("12");
		expect(formatCredits(412)).toBe("412");
	});

	it("shows nothing and nonsense as 0", () => {
		expect(formatCredits(0)).toBe("0");
		expect(formatCredits(-3)).toBe("0");
		expect(formatCredits(Number.NaN)).toBe("0");
	});

	it("counts one credit in the singular", () => {
		expect(creditsCount(1)).toBe("1 credit");
		expect(creditsCount(1.02)).toBe("1 credit");
		expect(creditsCount(0.5)).toBe("0.5 credits");
		expect(creditsCount(7)).toBe("7 credits");
		expect(creditsCount(0.01)).toBe("<0.1 credits");
	});
});

describe("formatRate", () => {
	it("shows a model's price next to Opus 5.5", () => {
		expect(formatRate(1)).toBe("1×");
		expect(formatRate(0.5)).toBe("0.5×");
		expect(formatRate(1 / 3)).toBe("0.33×");
		expect(formatRate(2)).toBe("2×");
	});

	it("shows nothing for a model without a rate", () => {
		expect(formatRate(null)).toBeUndefined();
		expect(formatRate(undefined)).toBeUndefined();
		expect(formatRate(0)).toBeUndefined();
	});
});

describe("creditsTone", () => {
	it("is ok from a tenth of the day up", () => {
		expect(creditsTone(day(412))).toBe("ok");
		expect(creditsTone(day(50))).toBe("ok");
	});

	it("is low under a tenth", () => {
		expect(creditsTone(day(49))).toBe("low");
		expect(creditsTone(day(0.3))).toBe("low");
	});

	it("is out at nothing left, or with no day at all", () => {
		expect(creditsTone(day(0))).toBe("out");
		expect(creditsTone(day(-1))).toBe("out");
		expect(creditsTone(day(0, 0))).toBe("out");
	});
});

describe("ringArcs", () => {
	it("draws what is left from the top", () => {
		const arcs = ringArcs(day(412), 6);
		expect(arcs.circumference).toBeCloseTo(C);
		expect(arcs.left).toBeCloseTo((412 / 500) * C);
		expect(arcs.held.length).toBe(0);
	});

	it("puts what the turn holds right after what is left", () => {
		const arcs = ringArcs(day(379, 500, 6, 100), 6);
		expect(arcs.held.start).toBeCloseTo(arcs.left);
		expect(arcs.held.length).toBeCloseTo((100 / 500) * C);
	});

	it("keeps a small hold visible", () => {
		expect(ringArcs(day(379, 500, 6, 0.4), 6).held.length).toBe(4);
	});

	it("never runs past the full circle", () => {
		const arcs = ringArcs(day(499, 500, 0, 9), 6);
		expect(arcs.held.start + arcs.held.length).toBeCloseTo(C);
		expect(ringArcs(day(600), 6).left).toBeCloseTo(C);
	});

	it("draws nothing for an empty or broken day", () => {
		expect(ringArcs(day(0), 6).left).toBe(0);
		expect(ringArcs(day(-5), 6).left).toBe(0);
		expect(ringArcs(day(5, 0), 6).left).toBe(0);
	});
});

describe("meterParts", () => {
	it("splits the day into used, held and the rest left", () => {
		const parts = meterParts(day(379, 500, 6, 9));
		expect(parts.used).toBeCloseTo(((500 - 379 - 9) / 500) * 100);
		expect(parts.held).toBeCloseTo((9 / 500) * 100);
	});

	it("stays inside the bar", () => {
		const parts = meterParts(day(0, 500, 0, 30));
		expect(parts.used + parts.held).toBeLessThanOrEqual(100);
		expect(meterParts(day(0, 0)).used).toBe(100);
	});
});

describe("the ring's state", () => {
	const allowance = { percent_left: 82, resets_in: "in about 5 hours", credits: { left: 412, total: 500 } };

	it("starts from the allowance, and is null where the host counts no credits", () => {
		expect(withAllowance(null, allowance)).toEqual(day(412));
		expect(withAllowance(day(10), { percent_left: 40, resets_in: "in 3 minutes" })).toBeNull();
		expect(withAllowance(day(10), null)).toBeNull();
	});

	it("keeps the turn's tally when the allowance comes back", () => {
		expect(withAllowance(day(420, 500, 6, 9), allowance)).toEqual(day(412, 500, 6, 9));
	});

	it("takes this chat's event whole", () => {
		const event = { session_id: "s1", used: 6.37, held: 9, left: 379, total: 500 };
		expect(applyCreditsEvent(day(412), event, true)).toEqual(day(379, 500, 6.37, 9));
	});

	it("takes only the day's credits from another chat's event", () => {
		const event = { session_id: "s2", used: 30, held: 12, left: 350, total: 500 };
		expect(applyCreditsEvent(day(379, 500, 6, 9), event, false)).toEqual(day(350, 500, 6, 9));
	});

	it("keeps the day when an event has no credits of the host's", () => {
		const event = { used: 2, held: 4, left: null, total: null };
		expect(applyCreditsEvent(day(379), event, true)).toEqual(day(379, 500, 2, 4));
	});

	it("can't start a ring from an event without the day", () => {
		expect(applyCreditsEvent(null, { used: 2, held: 4, left: null, total: null }, true)).toBeNull();
		expect(applyCreditsEvent(null, { used: 2, held: 4, left: 90, total: 500 }, true)).toEqual(
			day(90, 500, 2, 4),
		);
	});

	it("counts each turn from nothing, and holds nothing once it ends", () => {
		expect(turnStarted(day(379, 500, 6, 9))).toEqual(day(379));
		expect(turnEnded(day(379, 500, 6, 9))).toEqual(day(379, 500, 6, 0));
		expect(turnStarted(null)).toBeNull();
		expect(turnEnded(null)).toBeNull();
	});
});

describe("renewsIn", () => {
	const now = Date.parse("2026-12-22T19:00:00Z");

	it("counts hours, then minutes, to the allowance's renewal", () => {
		expect(renewsIn({ resets_at: "2026-12-23T00:00:00+00:00", resets_in: "x" }, now)).toBe("in 5 h");
		expect(renewsIn({ resets_at: "2026-12-22T19:40:00+00:00", resets_in: "x" }, now)).toBe("in 40 min");
		expect(renewsIn({ resets_at: "2026-12-22T19:00:10+00:00", resets_in: "x" }, now)).toBe("in 1 min");
	});

	it("falls back on the host's words, then nothing", () => {
		expect(renewsIn({ resets_in: "in about 5 hours" }, now)).toBe("in about 5 hours");
		expect(renewsIn(null, now)).toBe("");
	});
});
