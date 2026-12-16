import { beforeEach, describe, expect, it, vi } from "vitest";

// an editor on frappe.page, opened by the owner of a site created to copy a website
const boot = vi.hoisted(() => {
	const fp: Record<string, unknown> = { mount: "/s/acme" };
	(globalThis as any).window = { fp };
	return fp;
});
vi.mock("frappe-ui", () => ({ call: vi.fn() }));

import type { SiteClone } from "@/composables/useSiteClone";
import {
	answered,
	asLook,
	type CloneNext,
	forgetsStart,
	refusal,
	takeClone,
	takeOutcome,
} from "./cloneStart";
import { forgetStart, hasPendingStart, pendingStartClone, promptStartRedirect } from "./promptStart";

const QUEUED: SiteClone = { name: "c1", status: "Queued", source_url: "https://example.com" };
const PENDING = { url: "https://example.com", look: "as_is", failed: null, held: false };
const SURVEY = { name: "persona-survey" };
const SOURCE = { url: "https://example.com", look: "as_is" } as const;

/** What frappe-ui's call() rejects with when the server answers with an error. */
function serverError(status: number, exc_type?: string, messages = ["Internal Server Error"]) {
	return Object.assign(new Error(`take_clone ${exc_type ?? ""}`), { status, exc_type, messages });
}

describe("where the editor goes after take_clone", () => {
	it("follows a copy that started", () => {
		expect(takeOutcome({ outcome: "started", clone: QUEUED })).toEqual({
			step: "clone-progress",
			clone: QUEUED,
		});
	});

	it("waits for a copy that started without a view yet", () => {
		expect(takeOutcome({ outcome: "started", clone: null })).toEqual({ step: "clone-waiting" });
	});

	it("waits while another tab starts it", () => {
		expect(takeOutcome({ outcome: "elsewhere" })).toEqual({ step: "clone-waiting" });
	});

	it("offers a failed start again, with its message, address and look", () => {
		const failed = takeOutcome({
			outcome: "failed",
			message: "We can't copy that address.",
			url: "https://example.com",
			look: "redesign",
		});
		expect(failed).toEqual({
			step: "clone-look",
			error: "We can't copy that address.",
			url: "https://example.com",
			look: "redesign",
		});
	});

	it("goes on as usual when there is nothing to copy", () => {
		expect(takeOutcome({ outcome: "none" })).toEqual({ step: "survey" });
	});

	it("follows the answer of a request that came back", async () => {
		expect(await takeClone(() => Promise.resolve({ outcome: "elsewhere" }), SOURCE)).toEqual({
			step: "clone-waiting",
		});
		expect(await takeClone(() => Promise.resolve({ outcome: "none" }), SOURCE)).toEqual({ step: "survey" });
	});

	// a 504 comes while the server goes on starting the copy: it may well have started
	it.each([
		serverError(504),
		serverError(502, "ConnectionError"),
		new Error("Gateway Timeout"),
		new TypeError("Failed to fetch"),
		"aborted",
	])("waits for the copy when the request's answer is lost (%s)", async (error) => {
		expect(answered(error)).toBe(false);
		expect(await takeClone(() => Promise.reject(error), SOURCE)).toEqual({ step: "clone-waiting" });
	});

	// take_clone let go of the start and raised: waiting would only take it again, unasked, in 6 minutes
	it.each([
		[serverError(500, "JSONDecodeError"), ""],
		[serverError(403, "PermissionError", ["Not permitted"]), "Not permitted"],
		[
			serverError(429, "TooManyRequestsError", ["This site has tried 6 copies today."]),
			"This site has tried 6 copies today.",
		],
	])("offers the start again when the server refused it (%s)", async (error, message) => {
		expect(answered(error)).toBe(true);
		expect(refusal(error)).toBe(message);
		const next = await takeClone(() => Promise.reject(error), SOURCE);
		expect(next).toEqual({ step: "clone-look", error: message, ...SOURCE });
		expect(forgetsStart(next)).toBe(false);
	});
});

describe("when the editor forgets the site's start", () => {
	const steps: [CloneNext, boolean][] = [
		[{ step: "clone-progress", clone: QUEUED }, true],
		[{ step: "clone-waiting" }, true],
		[{ step: "survey" }, true],
		[{ step: "clone-look", error: "No", url: "https://example.com", look: "clean_up" }, false],
	];

	it.each(steps)("after %o: %s", (next, forgets) => {
		expect(forgetsStart(next)).toBe(forgets);
	});
});

describe("the home route with a website to copy", () => {
	beforeEach(() => {
		boot.start = { clone: { ...PENDING } };
	});

	it("sends the owner to onboarding, which starts the copy", () => {
		expect(pendingStartClone()).toEqual(PENDING);
		expect(hasPendingStart()).toBe(true);
		expect(promptStartRedirect()).toEqual(SURVEY);
	});

	// what onboarding does after take_clone answered, and after drop_clone
	it.each([
		["taken", () => forgetsStart(takeOutcome({ outcome: "started", clone: QUEUED })) && forgetStart()],
		["dropped", forgetStart],
	])("lets the owner through once the copy is %s", (_how, leave) => {
		leave();
		expect(pendingStartClone()).toBeNull();
		expect(hasPendingStart()).toBe(false);
		expect(promptStartRedirect()).toBeUndefined();
	});

	it("keeps sending the owner there while a failed start waits on them", () => {
		const next = takeOutcome({ outcome: "failed", message: "No", url: PENDING.url, look: "as_is" });
		if (forgetsStart(next)) forgetStart();
		expect(promptStartRedirect()).toEqual(SURVEY);
	});

	it("still sends a site's description there", () => {
		boot.start = { description: "A bakery in Pune" };
		expect(pendingStartClone()).toBeNull();
		expect(promptStartRedirect()).toEqual(SURVEY);
		forgetStart();
		expect(promptStartRedirect()).toBeUndefined();
	});
});

describe("a look", () => {
	it.each([
		["as_is", "as_is"],
		["redesign", "redesign"],
		[undefined, "clean_up"],
		["glitter", "clean_up"],
	])("%s is %s", (look, known) => {
		expect(asLook(look)).toBe(known);
	});
});
