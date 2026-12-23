import { describe, expect, it } from "vitest";
import {
	MAX_UPLOAD_BYTES,
	fileName,
	mediaKindOf,
	parseUploadAnswer,
	pickDropped,
	refusal,
	uploadErrorMessage,
	uploadReplyLine,
} from "./cardMedia";

const MB = 1024 * 1024;
const file = (name: string, type: string, size = 1000) => ({ name, type, size });

describe("what the upload card takes", () => {
	it("takes images and videos, and tells them apart", () => {
		expect(mediaKindOf(file("logo.png", "image/png"))).toBe("image");
		expect(mediaKindOf(file("hero.svg", "image/svg+xml"))).toBe("image");
		expect(mediaKindOf(file("clip.mp4", "video/mp4"))).toBe("video");
		expect(mediaKindOf(file("clip.mov", "video/quicktime"))).toBe("video");
		expect(mediaKindOf(file("notes.pdf", "application/pdf"))).toBeNull();
		expect(mediaKindOf(file("mystery", ""))).toBeNull();
	});

	it("refuses anything else by name", () => {
		expect(refusal(file("notes.pdf", "application/pdf"))).toBe("notes.pdf isn't an image or a video.");
		expect(refusal(file("logo.png", "image/png"))).toBe("");
	});

	it("refuses a file over the site's 25 MB before sending it", () => {
		expect(MAX_UPLOAD_BYTES).toBe(25 * MB);
		expect(refusal(file("clip.mp4", "video/mp4", 25 * MB))).toBe("");
		expect(refusal(file("clip.mp4", "video/mp4", 31.2 * MB))).toBe("clip.mp4 is 31.2 MB; the limit is 25 MB.");
	});

	it("takes the first image or video from a drop of several files", () => {
		const pdf = file("a.pdf", "application/pdf");
		const video = file("b.mp4", "video/mp4");
		expect(pickDropped([pdf, video, file("c.png", "image/png")])).toBe(video);
		// nothing usable: the first file, so the user hears why it was refused
		expect(pickDropped([pdf])).toBe(pdf);
		expect(pickDropped([])).toBeUndefined();
	});
});

describe("an upload that fails", () => {
	it("blames the connection, not the file size, when no answer came back", () => {
		const dropped = "The connection dropped before the upload finished. Check your connection and try again.";
		expect(uploadErrorMessage({ kind: "server", status: 0, message: "Upload failed" })).toBe(dropped);
		expect(uploadErrorMessage({ kind: "network", message: "Upload failed" })).toBe(dropped);
	});

	it("names the size limit on a 413, whatever page the edge sent", () => {
		expect(uploadErrorMessage({ kind: "server", status: 413, message: "Upload failed" })).toBe(
			"The file is over the 25 MB limit.",
		);
	});

	it("shows the server's own messages, without their markup", () => {
		const error = {
			kind: "server",
			status: 417,
			messages: ["File size exceeded the maximum allowed size of <b>25.0 MB</b>"],
		};
		expect(uploadErrorMessage(error)).toBe("File size exceeded the maximum allowed size of 25.0 MB");
	});

	it("says what went wrong when an edge answered with an HTML error page", () => {
		expect(uploadErrorMessage({ kind: "server", status: 500, messages: [], message: "Upload failed" })).toBe(
			"The server couldn't save the file (error 500). Try again in a moment.",
		);
		expect(uploadErrorMessage({ kind: "server", status: 403, messages: [] })).toBe(
			"You don't have permission to upload files here.",
		);
		expect(uploadErrorMessage({ kind: "server", status: 404, messages: [] })).toBe(
			"The upload failed (error 404). Try again.",
		);
	});

	it("falls back to the error's own message, then to a plain one", () => {
		expect(uploadErrorMessage(new Error("The server didn't send the file back. Try again."))).toBe(
			"The server didn't send the file back. Try again.",
		);
		expect(uploadErrorMessage(undefined)).toBe("The upload failed. Try again.");
	});
});

describe("an upload in the reply", () => {
	it("carries the exact file_url and whether it is an image or a video", () => {
		const media = { url: "/files/clip.mp4", kind: "video" as const, name: "clip.mp4" };
		expect(uploadReplyLine("Background video", media)).toBe(
			"Background video: /files/clip.mp4 (uploaded video)",
		);
	});

	it("reads back what uploadReplyLine wrote", () => {
		expect(parseUploadAnswer("/files/My%20Logo.png (uploaded image)")).toEqual({
			url: "/files/My%20Logo.png",
			kind: "image",
			name: "My Logo.png",
		});
		expect(parseUploadAnswer("/files/clip.mp4 (uploaded video)")?.kind).toBe("video");
	});

	it("reads a reply from before the kind was written as an image", () => {
		expect(parseUploadAnswer("/files/logo.png")).toEqual({
			url: "/files/logo.png",
			kind: "image",
			name: "logo.png",
		});
	});

	it("takes only same-site paths and https, never a protocol-relative or script URL", () => {
		expect(parseUploadAnswer("https://cdn.example.com/a.jpg (uploaded image)")?.url).toBe(
			"https://cdn.example.com/a.jpg",
		);
		expect(parseUploadAnswer("//evil.example/a.jpg (uploaded image)")).toBeNull();
		expect(parseUploadAnswer("javascript:alert(1)")).toBeNull();
		expect(parseUploadAnswer("a warm beach photo")).toBeNull();
	});

	it("names a file by its last path segment", () => {
		expect(fileName("/files/a/b/photo.jpg?v=2")).toBe("photo.jpg");
		expect(fileName("/files/100%")).toBe("100%");
	});
});
