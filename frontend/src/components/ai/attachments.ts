import { toast } from "frappe-ui";
import { computed, ref } from "vue";

import { AttachError, readAttachment } from "@/components/ai/attachmentReading";

/** Per message. The server caps images at their sum with a video's frames: twelve and eight. */
export const LIMITS = { image: 12, video: 1, document: 5 };
// As the server takes them (builder/ai/documents.py): a document at Frappe's default file size, and a
// message's documents within the edge's request size.
const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;
const MAX_DOCUMENTS_BYTES = 15 * 1024 * 1024;
/** What Bob reads as text, by extension, and the extension a nameless file of each type gets.
 * Any model reads these. */
const DOCUMENT_EXTENSIONS = ["pdf", "docx", "txt", "md", "markdown", "csv"];
const DOCUMENT_TYPES: Record<string, string> = {
	"application/pdf": "pdf",
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
	"text/plain": "txt",
	"text/markdown": "md",
	"text/csv": "csv",
};
/** 3D files Bob keeps and can link from a page, but can't look inside (MODEL_KINDS in
 * builder/ai/documents.py). They travel as documents. Browsers give most of them no type. */
const MODEL_EXTENSIONS = [
	"glb",
	"gltf",
	"fbx",
	"usd",
	"usda",
	"usdc",
	"usdz",
	"blend",
	"max",
	"ma",
	"mb",
	"c4d",
	"skp",
	"ztl",
];
const MODEL_TYPES: Record<string, string> = {
	"model/gltf-binary": "glb",
	"model/gltf+json": "gltf",
	"model/vnd.usdz+zip": "usdz",
};
const DOCUMENT_ACCEPT = [
	...[...DOCUMENT_EXTENSIONS, ...MODEL_EXTENSIONS].map((ext) => `.${ext}`),
	...Object.keys(DOCUMENT_TYPES),
	...Object.keys(MODEL_TYPES),
];
const UNSUPPORTED = "Attach images, a video, documents (PDF, Word, text, Markdown, CSV) or 3D files";
const OVER_LIMIT = `Attach up to ${LIMITS.image} images, ${LIMITS.video} video and ${LIMITS.document} documents per message`;

export type Kind = keyof typeof LIMITS;

/** One image the model sees: a picked image, or a frame of a video at `at` seconds. An SVG
 * also carries its own markup, which the server cleans and keeps for Bob to place. */
export interface AttachedImage {
	data: string;
	video?: string;
	at?: number;
	svg?: string;
}

/** A document the model reads as text: the server extracts it from `data`, a data URL. */
export interface AttachedDocument {
	name: string;
	data: string;
}

export interface Attachment {
	id: string;
	kind: Kind;
	name: string;
	size: number;
	images: AttachedImage[];
	document?: AttachedDocument;
}

/** A sent message's attachments as stored: the server saves `url` as a file. */
interface SentImage {
	url: string;
	video?: string;
	document?: string;
}

interface SentDocument {
	name: string;
	kind?: string;
	pages?: number;
	chars?: number;
	truncated?: boolean;
	scanned?: boolean;
}

export interface AttachmentChip {
	key: string;
	kind: Kind;
	label: string;
	thumb?: string;
	title?: string;
}

/** The images, video and documents attached to the message being written. A video becomes
 * frames here, in the browser: every vision model reads images, few read video. */
export class ChatAttachments {
	readonly items = ref<Attachment[]>([]);
	readonly reading = computed(() => this.items.value.some((a) => !isRead(a)));

	/** Attach what fits; one warning per reason a file was left out, however many were. Documents go to
	 * any model; images and video only to one that sees. */
	add = (files: File[], { vision = true, model = "This model" } = {}) => {
		const refused = new Set<string>();
		for (const file of files) {
			const kind = kindOf(file);
			if (!kind) refused.add(UNSUPPORTED);
			else if (kind !== "document" && !vision)
				refused.add(`${model} can't read images or video. Pick another model to attach them.`);
			else if (this.count(kind) >= LIMITS[kind]) refused.add(OVER_LIMIT);
			else if (kind === "document" && file.size > MAX_DOCUMENT_BYTES)
				refused.add(`${file.name} is over ${MAX_DOCUMENT_BYTES / 1024 / 1024} MB`);
			else if (kind === "document" && this.documentBytes() + file.size > MAX_DOCUMENTS_BYTES)
				refused.add("These documents are too large to send together");
			else this.start(file, kind);
		}
		refused.forEach((message) => toast.error(message));
	};

	/** Images read elsewhere (frappe.page's start images), attached as if picked here; what is over the limit stays out. */
	addImages = (images: AttachedImage[]) => {
		for (const image of images) {
			if (this.count("image") >= LIMITS.image) return;
			const id = `${Date.now()}-${Math.random()}`;
			const size = Math.floor((image.data.length * 3) / 4);
			this.items.value.push({ id, kind: "image", name: "image", size, images: [image] });
		}
	};

	remove = (id: string) => {
		this.items.value = this.items.value.filter((a) => a.id !== id);
	};

	/** Everything attached, emptied out for sending. */
	take(): { images: AttachedImage[]; documents: AttachedDocument[] } {
		const items = this.items.value;
		this.items.value = [];
		return {
			images: items.flatMap((a) => a.images),
			documents: items.flatMap((a) => (a.document ? [a.document] : [])),
		};
	}

	private count(kind: Kind): number {
		return this.items.value.filter((a) => a.kind === kind).length;
	}

	private documentBytes(): number {
		return this.items.value.reduce((sum, a) => sum + (a.kind === "document" ? a.size : 0), 0);
	}

	/** Listed at once, empty, so the chip shows while a video is read. */
	private start(file: File, kind: Kind) {
		const id = `${Date.now()}-${Math.random()}`;
		const name = kind === "document" ? documentName(file) : file.name || `pasted-${kind}`;
		this.items.value.push({ id, kind, name, size: file.size, images: [] });
		this.read(id, file, kind, name);
	}

	private async read(id: string, file: File, kind: Kind, name: string) {
		try {
			const read = await readAttachment(file, kind, name);
			const item = this.items.value.find((a) => a.id === id);
			if (item) Object.assign(item, read);
		} catch (error) {
			this.remove(id);
			toast.error(error instanceof AttachError ? error.message : unreadable(file, kind));
		}
	}
}

export function isRead(attachment: Attachment): boolean {
	return attachment.kind === "document" ? !!attachment.document : attachment.images.length > 0;
}

/** What the file picker offers: documents for any model, images and video for one that sees. */
export function acceptFor(vision: boolean): string {
	return [...(vision ? ["image/*", "video/*"] : []), ...DOCUMENT_ACCEPT].join(",");
}

export function kindOf(file: Pick<File, "name" | "type">): Kind | null {
	if (file.type.startsWith("image/") || /\.svg$/i.test(file.name)) return "image";
	if (file.type.startsWith("video/")) return "video";
	if (documentExtension(file)) return "document";
	return null;
}

/** Its own name when that says what it is (the server reads a document by its extension), else one that does. */
export function documentName(file: Pick<File, "name" | "type">): string {
	const ext = documentExtension(file);
	return nameExtension(file.name) === ext ? file.name : `${file.name || "pasted"}.${ext}`;
}

function documentExtension(file: Pick<File, "name" | "type">): string | null {
	const ext = nameExtension(file.name);
	if (DOCUMENT_EXTENSIONS.includes(ext) || MODEL_EXTENSIONS.includes(ext)) return ext;
	return DOCUMENT_TYPES[file.type] ?? MODEL_TYPES[file.type] ?? null;
}

/** Whether a document's name makes it a 3D file, which its chip shows with its own icon. */
export function isModelName(name: string): boolean {
	return MODEL_EXTENSIONS.includes(nameExtension(name));
}

function nameExtension(name: string): string {
	return name.includes(".") ? name.split(".").pop()!.toLowerCase() : "";
}

function unreadable(file: File, kind: Kind): string {
	return kind === "video" ? `Couldn't read ${file.name}. Try an MP4 or WebM.` : `Couldn't read ${file.name}`;
}

/** Chips for a sent message: one per image, one per video, one per document. */
export function sentAttachmentChips(metadata?: Record<string, any>): AttachmentChip[] {
	if (metadata?.attachedImageUrl)
		return [{ key: "image", kind: "image", label: "Image", thumb: metadata.attachedImageUrl }];
	const chips: AttachmentChip[] = [];
	(metadata?.attachedImages as SentImage[] | undefined)?.forEach((image, i) => {
		if (image.document) return; // a scanned PDF's pages: its document's chip stands for them
		const key = image.video ? `video:${image.video}` : `image:${i}`;
		if (!chips.some((c) => c.key === key))
			chips.push({
				key,
				kind: image.video ? "video" : "image",
				label: image.video ? "Video" : "Image",
				thumb: image.url,
			});
	});
	(metadata?.attachedDocuments as SentDocument[] | undefined)?.forEach((sent, i) => {
		chips.push({ key: `document:${i}`, kind: "document", label: sent.name, title: documentTitle(sent) });
	});
	return chips;
}

/** What a document's chip says on hover: how much of it Bob read. */
export function documentTitle(sent: SentDocument): string {
	if (isModelName(sent.name)) return `${sent.name}: 3D file`;
	if (sent.scanned) return `${sent.name}: scanned, sent as page images`;
	const pages = sent.pages ? `${sent.pages} page${sent.pages === 1 ? "" : "s"}` : "";
	const size = pages || (sent.chars !== undefined ? `${sent.chars.toLocaleString()} characters` : "");
	const cut = sent.truncated ? ", only partly read" : "";
	return size ? `${sent.name}: ${size}${cut}` : sent.name;
}

export function sentImages(images: AttachedImage[]): SentImage[] {
	// an SVG's markup goes to the server, not into the chat's copy of the message
	return images.map(({ data, video, at }) => ({ url: data, ...(video ? { video, at } : {}) }));
}

export function sentDocuments(documents: AttachedDocument[]): SentDocument[] {
	return documents.map(({ name }) => ({ name }));
}
