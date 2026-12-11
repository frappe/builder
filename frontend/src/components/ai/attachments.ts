import { toast } from "frappe-ui";
import { computed, ref } from "vue";

import { AttachError, readAttachment } from "@/components/ai/attachmentReading";
// one list of what Bob takes, for the server and the editor
import fileKinds from "../../../../builder/ai/file_kinds.json";

/** Per message. The server caps images at their sum with a video's frames: twelve and eight. */
export const LIMITS = { image: 12, video: 1, document: 5 };
// As the server takes them (builder/ai/documents.py): a document at Frappe's default file size, and a
// message's documents within the edge's request size.
const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;
const MAX_DOCUMENTS_BYTES = 15 * 1024 * 1024;
/** The kinds of file Bob takes besides images and video, as the server takes them: by extension, and
 * by the type a browser gives a file. They all travel as documents. */
interface FileKind {
	what: string;
	extensions: Record<string, string>;
	types: Record<string, string>;
}
const FILE_KINDS: Record<string, FileKind> = fileKinds;
/** What a kind's file tells about itself: the editor reads some before sending it, the server learns the
 * rest (builder/ai/file_kinds.py). A font's are its `family`, and the `font_file` it is installed as. */
export type Facts = Record<string, string>;
/** How the chat shows a kind: its chip's icon (Tailwind only builds the icons it finds written out), and
 * what the chip adds on hover from the file's facts. */
const SHOWN: Record<string, { icon: string; detail?: (facts: Facts) => string | undefined }> = {
	document: { icon: "lucide-file-text" },
	model: { icon: "lucide-box" },
	font: { icon: "lucide-type", detail: (facts) => facts.family },
};
const KIND_OF_EXTENSION = new Map(
	Object.entries(FILE_KINDS).flatMap(([key, kind]) => Object.keys(kind.extensions).map((ext): [string, string] => [ext, key])),
);
const EXTENSION_OF_TYPE = new Map(Object.values(FILE_KINDS).flatMap((kind) => Object.entries(kind.types)));
const FILE_ACCEPT = [...[...KIND_OF_EXTENSION.keys()].map((ext) => `.${ext}`), ...EXTENSION_OF_TYPE.keys()];
/** "documents, 3D files or fonts" */
export const ATTACHABLE_FILES = listed(Object.values(FILE_KINDS).map((kind) => kind.what));
const UNSUPPORTED = `Attach images, a video, ${ATTACHABLE_FILES}`;
const OVER_LIMIT = `Attach up to ${LIMITS.image} images, ${LIMITS.video} video and ${LIMITS.document} files per message`;

export type Kind = keyof typeof LIMITS;

/** One image the model sees: a picked image, or a frame of a video at `at` seconds. An SVG
 * also carries its own markup, which the server cleans and keeps for Bob to place. */
export interface AttachedImage {
	data: string;
	video?: string;
	at?: number;
	svg?: string;
}

/** Any other file, as a data URL: the server reads a document's text from it, keeps a 3D file, installs
 * a font, going by the facts the editor read from it. */
export interface AttachedDocument {
	name: string;
	data: string;
	facts?: Facts;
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
	facts?: Facts;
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
				refused.add("These files are too large to send together");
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

/** What the file picker offers: documents, 3D files and fonts for any model, images and video for one that
 * sees. */
export function acceptFor(vision: boolean): string {
	return [...(vision ? ["image/*", "video/*"] : []), ...FILE_ACCEPT].join(",");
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
	return KIND_OF_EXTENSION.has(ext) ? ext : (EXTENSION_OF_TYPE.get(file.type) ?? null);
}

/** The kind of file a document's name makes it: "document" (one Bob reads), "model", "font". */
export function fileKindOf(name: string): string | undefined {
	return KIND_OF_EXTENSION.get(nameExtension(name));
}

/** The icon of a document's chip. */
export function fileIcon(name: string): string {
	return SHOWN[fileKindOf(name) ?? ""]?.icon ?? "lucide-file";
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

/** What a document's chip says on hover: how much of it Bob read, or what it is. */
export function documentTitle(sent: SentDocument): string {
	const kind = fileKindOf(sent.name);
	if (kind && kind !== "document") {
		const what = FILE_KINDS[kind].extensions[nameExtension(sent.name)];
		const detail = SHOWN[kind]?.detail?.(sent.facts ?? {});
		return detail ? `${sent.name}: ${what}, ${detail}` : `${sent.name}: ${what}`;
	}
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
	return documents.map(({ name, facts }) => ({ name, ...(facts ? { facts } : {}) }));
}

/** "a, b or c" */
function listed(items: string[]): string {
	return items.length > 1 ? `${items.slice(0, -1).join(", ")} or ${items[items.length - 1]}` : (items[0] ?? "");
}
