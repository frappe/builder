import { describe, expect, it } from "vitest";
import { cardAnswers, labelOfQuestion, type UIElement } from "./cardAnswers";
import { uploadReplyLine } from "./cardMedia";

const photos: UIElement = { kind: "choices", options: [{ label: "Beach" }, { label: "City" }] };
const actions: UIElement = { kind: "actions", buttons: [{ label: "Use it" }] };
const logo = { url: "/files/logo.png", kind: "image" as const, name: "logo.png" };
const clip = { url: "/files/clip.mp4", kind: "video" as const, name: "clip.mp4" };

describe("an upload on an answered card", () => {
	it("shows the file, not its URL, under its own label", () => {
		const ui = [{ kind: "upload", label: "Logo" }, actions];
		const reply = ["Use it", uploadReplyLine("Logo", logo)].join("\n");
		expect(cardAnswers(ui, reply)).toEqual([{ question: "Logo", answer: "logo.png", media: logo }]);
	});

	it("keeps a video a video", () => {
		const ui = [{ kind: "text", text: "Got a clip for the hero?" }, { kind: "upload" }, actions];
		const reply = uploadReplyLine(labelOfQuestion(ui, 1), clip);
		expect(reply).toBe("Got a clip for the hero?: /files/clip.mp4 (uploaded video)");
		expect(cardAnswers(ui, reply)[0].media).toEqual(clip);
	});

	it("names an unlabelled 'or upload your own' so its file still pairs up", () => {
		const ui = [photos, { kind: "upload" }, actions];
		const label = labelOfQuestion(ui, 1, "Which photo for the hero?");
		expect(label).toBe("Your upload");
		const reply = ["Use it", uploadReplyLine(label, logo)].join("\n");
		expect(cardAnswers(ui, reply, "Which photo for the hero?")).toEqual([
			{ question: "Your upload", answer: "logo.png", media: logo },
		]);
	});

	it("shows a reply from before uploads named their kind as an image", () => {
		const ui = [{ kind: "upload", label: "Logo" }, actions];
		expect(cardAnswers(ui, "Use it\nLogo: /files/logo.png")[0]).toEqual({
			question: "Logo",
			answer: "logo.png",
			media: logo,
		});
	});

	it("leaves other answers as text, even one that looks like a path", () => {
		const ui = [{ kind: "input", label: "Page route" }, actions];
		expect(cardAnswers(ui, "Use it\nPage route: /files/about")).toEqual([
			{ question: "Page route", answer: "/files/about" },
		]);
	});
});
