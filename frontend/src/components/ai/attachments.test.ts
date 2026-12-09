import { toast } from "frappe-ui";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("frappe-ui", () => ({ toast: { error: vi.fn(), warning: vi.fn() } }));

import {
	ChatAttachments,
	LIMITS,
	acceptFor,
	documentName,
	documentTitle,
	isModelName,
	isRead,
	kindOf,
	sentAttachmentChips,
	sentImages,
} from "./attachments";

const MB = 1024 * 1024;
// enough of a File for attaching: reading one goes through the FileReader stubbed below
const file = (name: string, type = "", size = 100) => ({ name, type, size }) as File;
const settled = () => new Promise((resolve) => setTimeout(resolve, 0));

class StubReader {
	result = "";
	onload: (() => void) | null = null;
	onerror: (() => void) | null = null;
	readAsDataURL(read: File) {
		this.result = `data:${read.type || "application/octet-stream"};base64,AAAA`;
		queueMicrotask(() => this.onload?.());
	}
}

beforeEach(() => {
	vi.stubGlobal("FileReader", StubReader);
	vi.mocked(toast.error).mockReset();
});

afterEach(() => vi.unstubAllGlobals());

describe("what can be attached", () => {
	it("tells images, video and documents apart", () => {
		expect(kindOf(file("shot.png", "image/png"))).toBe("image");
		expect(kindOf(file("logo.svg", "image/svg+xml"))).toBe("image");
		expect(kindOf(file("logo.svg"))).toBe("image");
		expect(kindOf(file("demo.mp4", "video/mp4"))).toBe("video");
		expect(kindOf(file("menu.pdf", "application/pdf"))).toBe("document");
		const docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
		expect(kindOf(file("cv.docx", docx))).toBe("document");
		expect(kindOf(file("notes.txt", "text/plain"))).toBe("document");
		expect(kindOf(file("README.md"))).toBe("document");
		expect(kindOf(file("post.markdown"))).toBe("document");
		// Windows hands a CSV over as an Excel file
		expect(kindOf(file("prices.CSV", "application/vnd.ms-excel"))).toBe("document");
	});

	it("leaves out what Bob can't read", () => {
		for (const [name, type] of [
			["page.html", "text/html"],
			["letter.doc", "application/msword"],
			["site.zip", "application/zip"],
			["README", ""],
		]) {
			expect(kindOf(file(name, type)), name).toBeNull();
		}
	});

	it("takes the common 3D scene formats and 3D apps' own files as documents", () => {
		for (const name of ["chair.glb", "chair.gltf", "rig.fbx", "set.usd", "set.usda", "set.usdc", "room.USDZ"])
			expect(kindOf(file(name)), name).toBe("document");
		for (const name of ["a.blend", "a.max", "a.ma", "a.mb", "a.c4d", "a.skp", "a.ztl"])
			expect(kindOf(file(name)), name).toBe("document");
		expect(documentName(file("", "model/gltf-binary"))).toBe("pasted.glb");
		for (const name of ["part.stl", "mesh.obj", "body.step"]) expect(kindOf(file(name)), name).toBeNull();
	});

	it("shows a 3D file as one on its chip", () => {
		expect(isModelName("chair.glb")).toBe(true);
		expect(isModelName("menu.pdf")).toBe(false);
		expect(documentTitle({ name: "chair.glb", kind: "glb", chars: 0 })).toBe("chair.glb: 3D file");
	});

	it("names a document by an extension the server reads", () => {
		expect(documentName(file("menu.pdf", "application/pdf"))).toBe("menu.pdf");
		expect(documentName(file("", "text/plain"))).toBe("pasted.txt");
		expect(documentName(file("notes", "text/markdown"))).toBe("notes.md");
	});

	it("takes twelve images, a video and five documents per message", () => {
		expect(LIMITS).toEqual({ image: 12, video: 1, document: 5 });
	});

	it("offers documents to every model, images and video to one that sees", () => {
		expect(acceptFor(true).split(",")).toEqual(
			expect.arrayContaining(["image/*", "video/*", ".pdf", ".docx", ".glb", ".blend"]),
		);
		const blind = acceptFor(false).split(",");
		expect(blind).toEqual(
			expect.arrayContaining([".pdf", ".docx", ".txt", ".md", ".csv", "application/pdf"]),
		);
		expect(blind).not.toContain("image/*");
		expect(blind).not.toContain("video/*");
	});
});

describe("ChatAttachments", () => {
	it("attaches a document for a model without vision, and refuses its images", async () => {
		const attachments = new ChatAttachments();
		attachments.add([file("menu.pdf", "application/pdf"), file("shot.png", "image/png")], {
			vision: false,
			model: "GPT-Text",
		});
		expect(attachments.items.value.map((a) => a.kind)).toEqual(["document"]);
		expect(toast.error).toHaveBeenCalledWith(
			"GPT-Text can't read images or video. Pick another model to attach them.",
		);
		expect(attachments.reading.value).toBe(true);
		await settled();
		expect(isRead(attachments.items.value[0])).toBe(true);
		expect(attachments.take()).toEqual({
			images: [],
			documents: [{ name: "menu.pdf", data: "data:application/pdf;base64,AAAA" }],
		});
		expect(attachments.items.value).toEqual([]);
	});

	it("keeps to the document count and sizes, one warning for each reason", () => {
		const attachments = new ChatAttachments();
		const documents = Array.from({ length: LIMITS.document + 2 }, (_, i) => file(`${i}.txt`, "text/plain"));
		attachments.add(documents);
		expect(attachments.items.value).toHaveLength(LIMITS.document);
		expect(toast.error).toHaveBeenCalledTimes(1);

		const sized = new ChatAttachments();
		sized.add([file("huge.pdf", "application/pdf", 10 * MB + 1)]);
		expect(toast.error).toHaveBeenLastCalledWith("huge.pdf is over 10 MB");
		sized.add([file("a.pdf", "application/pdf", 8 * MB), file("b.pdf", "application/pdf", 8 * MB)]);
		expect(sized.items.value.map((a) => a.name)).toEqual(["a.pdf"]);
		expect(toast.error).toHaveBeenLastCalledWith("These documents are too large to send together");
	});
});

describe("ChatAttachments.addImages", () => {
	it("attaches images read elsewhere as read ones, up to the image limit", () => {
		const attachments = new ChatAttachments();
		const images = Array.from({ length: LIMITS.image + 1 }, (_, i) => ({ data: `data:image/png;base64,${i}` }));
		attachments.addImages(images);
		expect(attachments.items.value).toHaveLength(LIMITS.image);
		expect(attachments.reading.value).toBe(false);
		expect(attachments.take().images).toEqual(images.slice(0, LIMITS.image));
	});
});

describe("a sent message's chips", () => {
	it("shows a chip per image, per video and per document, and none for a scan's pages", () => {
		const chips = sentAttachmentChips({
			attachedImages: [
				{ url: "/a.png" },
				{ url: "/f1.jpg", video: "demo.mp4" },
				{ url: "/f2.jpg", video: "demo.mp4" },
				{ url: "/p1.webp", document: "scan.pdf" },
			],
			attachedDocuments: [
				{ name: "menu.pdf", kind: "pdf", pages: 3 },
				{ name: "scan.pdf", kind: "pdf", pages: 9, scanned: true },
			],
		});
		expect(chips.map((c) => [c.kind, c.label])).toEqual([
			["image", "Image"],
			["video", "Video"],
			["document", "menu.pdf"],
			["document", "scan.pdf"],
		]);
		expect(chips[2].title).toBe("menu.pdf: 3 pages");
		expect(chips[3].title).toBe("scan.pdf: scanned, sent as page images");
	});

	it("says how much of a document Bob read", () => {
		expect(documentTitle({ name: "a.pdf", pages: 1 })).toBe("a.pdf: 1 page");
		expect(documentTitle({ name: "n.md", chars: 1200 })).toBe(`n.md: ${(1200).toLocaleString()} characters`);
		expect(documentTitle({ name: "b.txt", chars: 40000, truncated: true })).toContain("only partly read");
	});

	it("keeps an SVG's markup out of the chat's copy of the message", () => {
		expect(sentImages([{ data: "data:image/webp;base64,AA", svg: "<svg/>" }])).toEqual([
			{ url: "data:image/webp;base64,AA" },
		]);
	});
});
