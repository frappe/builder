/** Pictures and videos on an agent card: the URLs the model sends, and the
 * user's own file going up through an `upload` atom — what the card takes,
 * what it refuses before sending, how a failure reads, and how the result
 * rides the reply to the model. */

export type MediaKind = "image" | "video";

export interface UploadedMedia {
	url: string;
	kind: MediaKind;
	name: string;
}

export const ACCEPTED_TYPES = "image/*,video/*";

// The site's max_file_size (25 MB in common_site_config). Refusing here saves
// sending a big video only to be told no at the end.
export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;

type FileFacts = Pick<File, "name" | "size" | "type">;

/** Same-origin paths and https only: the spec comes from the model. */
export function safeSrc(src: unknown): boolean {
	if (typeof src !== "string" || !src) return false;
	return src.startsWith("/") || src.startsWith("https://");
}

export function mediaKindOf(file: Pick<File, "type">): MediaKind | null {
	if (file.type.startsWith("image/")) return "image";
	if (file.type.startsWith("video/")) return "video";
	return null;
}

/** Why the card won't send this file, or "" when it will. */
export function refusal(file: FileFacts): string {
	if (!mediaKindOf(file)) return `${file.name} isn't an image or a video.`;
	if (file.size > MAX_UPLOAD_BYTES) {
		return `${file.name} is ${formatMB(file.size)}; the limit is ${formatMB(MAX_UPLOAD_BYTES)}.`;
	}
	return "";
}

/** The one file to take from a drop: the first image or video, else the first
 * file, so the user hears why it was refused rather than nothing. */
export function pickDropped<T extends Pick<File, "type">>(files: T[]): T | undefined {
	return files.find((file) => mediaKindOf(file)) ?? files[0];
}

/** What the user reads when an upload fails. frappe-ui blames the file size for
 * any dropped connection (status 0), and says only "Upload failed" when an
 * edge answers with an HTML error page. */
export function uploadErrorMessage(error: unknown): string {
	const e = (error ?? {}) as { kind?: string; status?: number; messages?: string[]; message?: string };
	if (e.kind === "network" || e.status === 0) {
		return "The connection dropped before the upload finished. Check your connection and try again.";
	}
	if (e.status === 413) return `The file is over the ${formatMB(MAX_UPLOAD_BYTES)} limit.`;
	const server = (e.messages || []).map(stripTags).filter(Boolean).join(" ");
	if (server) return server;
	if (e.status === 403) return "You don't have permission to upload files here.";
	if (e.status && e.status >= 500) {
		return `The server couldn't save the file (error ${e.status}). Try again in a moment.`;
	}
	if (e.status) return `The upload failed (error ${e.status}). Try again.`;
	return e.message || "The upload failed. Try again.";
}

/** "Logo: /files/logo.png (uploaded image)": the exact file_url the model
 * places, and what it is, so a video goes in a video block, not an image. */
export function uploadReplyLine(label: string, media: UploadedMedia): string {
	return `${label}: ${media.url} (uploaded ${media.kind})`;
}

/** The upload an answer written by uploadReplyLine names, or null. A reply from
 * before the kind was written ("Logo: /files/logo.png") is an image: the card
 * took nothing else then. A protocol-relative "//host" would load off-site. */
export function parseUploadAnswer(answer: string): UploadedMedia | null {
	const match = /^(\/(?!\/)\S+|https:\/\/\S+)(?: \(uploaded (image|video)\))?$/.exec(answer.trim());
	if (!match) return null;
	return { url: match[1], kind: (match[2] as MediaKind) || "image", name: fileName(match[1]) };
}

export function fileName(url: string): string {
	const last = url.split(/[?#]/)[0].split("/").pop() || url;
	try {
		return decodeURIComponent(last);
	} catch {
		return last;
	}
}

function formatMB(bytes: number): string {
	const mb = bytes / 1024 / 1024;
	return `${Number.isInteger(mb) ? mb : mb.toFixed(1)} MB`;
}

// Frappe's server messages may carry markup; the card renders text.
function stripTags(message: unknown): string {
	return String(message ?? "")
		.replace(/<[^>]*>/g, "")
		.trim();
}
