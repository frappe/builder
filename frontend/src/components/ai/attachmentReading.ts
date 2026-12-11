/** Reading an attached file in the browser: an image downscaled for the model, a video as frames, any
 * other file as the data URL the server reads it from, and a font's family name, as the editor's font
 * upload reads it. */

import { toast } from "frappe-ui";

import {
	fileKindOf,
	type AttachedDocument,
	type AttachedImage,
	type Facts,
	type Kind,
} from "@/components/ai/attachments";

const MAX_FRAMES = 8;
const SECONDS_PER_FRAME = 3;
// Past this, eight frames are too far apart to follow what happens between them.
const MAX_VIDEO_SECONDS = 120;
// Claude reads up to 2576px, but an image's tokens grow with its area: this keeps a
// screenshot near 1.8k tokens and a full message well inside one request.
const MAX_EDGE = 1568;
// A vector draws crisp at any size, so a small logo is drawn this large for the model to see its detail.
const VECTOR_EDGE = 1024;
const PASS_THROUGH_BYTES = 1024 * 1024;
const PASS_THROUGH_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
const LOAD_TIMEOUT = 15000;
// builder/ai/svg_sanitizer.py takes an SVG's original up to this
const MAX_SVG_BYTES = 1024 * 1024;

/** A file read fine but can't be attached; its message is for the user. */
export class AttachError extends Error {}

export async function readAttachment(
	file: File,
	kind: Kind,
	name: string,
): Promise<{ images?: AttachedImage[]; document?: AttachedDocument }> {
	if (kind === "document") return { document: await documentData(file, name) };
	if (kind === "video") return { images: await videoFrames(file) };
	if (!isVector(file)) return { images: [{ data: await imageData(file) }] };
	// The model sees the raster; the markup is what Bob can place as a vector.
	const image: AttachedImage = { data: await imageData(file, true) };
	if (file.size <= MAX_SVG_BYTES) image.svg = await file.text();
	else toast.warning(`${file.name} is over 1 MB: Bob gets it as an image, without its vector`);
	return { images: [image] };
}

async function documentData(file: File, name: string): Promise<AttachedDocument> {
	const attached: AttachedDocument = { name, data: await fileData(file) };
	const facts = await FACTS[fileKindOf(name) ?? ""]?.(file);
	if (facts && Object.keys(facts).length) attached.facts = facts;
	return attached;
}

/** What the editor reads from a file of a kind for the server to go by, where the server can't read it
 * itself: the server has no WOFF2 decompressor, so a font's name. */
const FACTS: Record<string, (file: File) => Promise<Facts>> = {
	font: async (file) => {
		const family = await fontFamily(file);
		return family ? { family } : {};
	},
};

/** The name a font gives itself. Reading a WOFF2 first fetches a decompressor, so it may fail or hang;
 * then the server names the font after its file. */
async function fontFamily(file: File): Promise<string | undefined> {
	const { getFontNameFromFile } = await import("@/utils/helpers");
	let timer: ReturnType<typeof setTimeout> | undefined;
	const timeout = new Promise<undefined>((resolve) => (timer = setTimeout(resolve, LOAD_TIMEOUT)));
	try {
		return await Promise.race([getFontNameFromFile(file), timeout]);
	} catch {
		return undefined;
	} finally {
		clearTimeout(timer);
	}
}

function isVector(file: File): boolean {
	return file.type === "image/svg+xml" || /\.svg$/i.test(file.name);
}

async function imageData(file: File, vector = false): Promise<string> {
	const url = URL.createObjectURL(file);
	try {
		const img = new Image();
		img.src = url;
		await loaded(img, "load");
		if (vector) return encode(img, ...vectorSize(img), "image/webp");
		const small = Math.max(img.naturalWidth, img.naturalHeight) <= MAX_EDGE;
		if (small && file.size <= PASS_THROUGH_BYTES && PASS_THROUGH_TYPES.includes(file.type)) {
			return await fileData(file);
		}
		return encode(img, img.naturalWidth, img.naturalHeight, "image/webp");
	} finally {
		URL.revokeObjectURL(url);
	}
}

/** VECTOR_EDGE on the long edge; square for an SVG with no size of its own (Firefox gives it none). */
function vectorSize(img: HTMLImageElement): [number, number] {
	const edge = Math.max(img.naturalWidth, img.naturalHeight);
	if (!edge) return [VECTOR_EDGE, VECTOR_EDGE];
	return [(img.naturalWidth * VECTOR_EDGE) / edge, (img.naturalHeight * VECTOR_EDGE) / edge];
}

/** Evenly spaced frames, a frame for every few seconds up to MAX_FRAMES, each
 * taken mid-span so neither a black first frame nor the last one is picked. */
async function videoFrames(file: File): Promise<AttachedImage[]> {
	const url = URL.createObjectURL(file);
	const video = document.createElement("video");
	video.muted = true;
	video.preload = "auto";
	try {
		video.src = url;
		await loaded(video, "loadeddata");
		const duration = await durationOf(video);
		if (duration > MAX_VIDEO_SECONDS) {
			const limit = `${MAX_VIDEO_SECONDS / 60} minutes`;
			throw new AttachError(`${file.name} is ${clock(duration)} long. Attach a video up to ${limit}.`);
		}
		const count =
			duration > 0 ? Math.min(MAX_FRAMES, Math.max(3, Math.ceil(duration / SECONDS_PER_FRAME))) : 1;
		const frames: AttachedImage[] = [];
		for (let i = 0; i < count; i++) {
			const at = duration > 0 ? ((i + 0.5) * duration) / count : 0;
			video.currentTime = at;
			await loaded(video, "seeked");
			const data = encode(video, video.videoWidth, video.videoHeight, "image/jpeg");
			frames.push({ data, video: file.name || "video", at: Math.round(at * 10) / 10 });
		}
		return frames;
	} finally {
		video.removeAttribute("src");
		URL.revokeObjectURL(url);
	}
}

/** A MediaRecorder webm (most screen recordings) reports no duration until the
 * browser has seeked to its end. */
async function durationOf(video: HTMLVideoElement): Promise<number> {
	if (Number.isFinite(video.duration)) return video.duration;
	video.currentTime = Number.MAX_SAFE_INTEGER;
	await loaded(video, "seeked");
	return Number.isFinite(video.duration) ? video.duration : 0;
}

function clock(seconds: number): string {
	const whole = Math.round(seconds);
	return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function encode(source: CanvasImageSource, width: number, height: number, type: string): string {
	const scale = Math.min(1, MAX_EDGE / Math.max(width, height, 1));
	const canvas = document.createElement("canvas");
	canvas.width = Math.max(1, Math.round(width * scale));
	canvas.height = Math.max(1, Math.round(height * scale));
	canvas.getContext("2d")!.drawImage(source, 0, 0, canvas.width, canvas.height);
	const data = canvas.toDataURL(type, 0.85);
	// Safari can't encode WebP and hands back a far larger PNG
	return data.startsWith(`data:${type}`) ? data : canvas.toDataURL("image/jpeg", 0.85);
}

function loaded(el: HTMLElement, event: string): Promise<void> {
	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => done(new Error(`${event} timed out`)), LOAD_TIMEOUT);
		const ok = () => done();
		const fail = () => done(new Error(`${event} failed`));
		function done(error?: Error) {
			clearTimeout(timer);
			el.removeEventListener(event, ok);
			el.removeEventListener("error", fail);
			if (error) reject(error);
			else resolve();
		}
		el.addEventListener(event, ok);
		el.addEventListener("error", fail);
	});
}

function fileData(file: File): Promise<string> {
	return new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => resolve(reader.result as string);
		reader.onerror = () => reject(reader.error);
		reader.readAsDataURL(file);
	});
}
