import type { UploadedFile, UploadOptions } from "frappe-ui";
import { ref } from "vue";
import { mediaKindOf, refusal, uploadErrorMessage, type UploadedMedia } from "./cardMedia";

type Send = (file: File, options: UploadOptions) => Promise<UploadedFile>;

interface UploadEvents {
	/** A new file is going up: the one there before is replaced from now. */
	onStart(): void;
	onDone(media: UploadedMedia): void;
	/** Once per upload, however it ends, so the card never waits on one forever. */
	onSettle(): void;
}

const ENDPOINT = "/api/method/builder.api.upload_builder_asset";
const FOLDER = "Home/Builder Uploads";

/** One upload atom's file: refused before it is sent, sent, failed (and kept
 * for a retry), or cancelled. `send` is frappe-ui's upload, the one path both
 * the picker and a drop take. */
export class CardUpload {
	readonly uploading = ref(false);
	/** The file on its way, or the one that last failed on the way. */
	readonly file = ref<File | null>(null);
	readonly error = ref("");
	// Only a file that failed on the way can be retried; a refused one would fail again.
	readonly canRetry = ref(false);
	private controller: AbortController | null = null;
	// Each start bumps it, so a cancelled or superseded upload can't land late.
	private attempt = 0;

	constructor(
		private send: Send,
		private events: UploadEvents,
	) {}

	async start(file: File): Promise<void> {
		const refused = refusal(file);
		if (refused) {
			// The upload already there stays: a wrong file dropped by mistake replaces nothing.
			this.error.value = refused;
			this.canRetry.value = false;
			return;
		}
		const mine = this.begin(file);
		try {
			const media = await this.sendPublic(file);
			if (mine === this.attempt) this.events.onDone(media);
		} catch (failure) {
			if (mine !== this.attempt) return;
			this.error.value = uploadErrorMessage(failure);
			this.canRetry.value = true;
		} finally {
			if (mine === this.attempt) this.settle();
		}
	}

	retry(): Promise<void> | undefined {
		if (this.canRetry.value && this.file.value) return this.start(this.file.value);
	}

	cancel() {
		if (!this.uploading.value) return;
		this.attempt += 1;
		this.controller?.abort();
		this.file.value = null;
		this.settle();
	}

	private begin(file: File): number {
		this.controller?.abort();
		this.controller = new AbortController();
		this.file.value = file;
		this.error.value = "";
		this.canRetry.value = false;
		this.uploading.value = true;
		this.events.onStart();
		return ++this.attempt;
	}

	private async sendPublic(file: File): Promise<UploadedMedia> {
		const result = await this.send(file, {
			// frappe-ui treats an unset `private` as private; the page needs it public
			private: false,
			folder: FOLDER,
			upload_endpoint: ENDPOINT,
			signal: this.controller?.signal,
		});
		// a 200 that isn't the File doc (an edge's HTML page) still has no file to show
		if (typeof result?.file_url !== "string") {
			throw new Error("The server didn't send the file back. Try again.");
		}
		return { url: result.file_url, kind: mediaKindOf(file) || "image", name: result.file_name || file.name };
	}

	private settle() {
		this.uploading.value = false;
		this.controller = null;
		this.events.onSettle();
	}
}
