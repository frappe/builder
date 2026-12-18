import { describe, expect, it, vi } from "vitest";
import { CardUpload } from "./cardUpload";

const MB = 1024 * 1024;
const file = (name: string, type: string, size = 1000) => ({ name, type, size }) as File;

/** A send whose answer the test gives, when it likes. */
function deferredSend() {
	const calls: { resolve: (value: any) => void; reject: (error: any) => void; options: any }[] = [];
	const send = vi.fn(
		(_file: File, options: any) =>
			new Promise<any>((resolve, reject) => calls.push({ resolve, reject, options })),
	);
	return { send, calls };
}

function setup() {
	const { send, calls } = deferredSend();
	const events = { onStart: vi.fn(), onDone: vi.fn(), onSettle: vi.fn() };
	return { upload: new CardUpload(send, events), send, calls, events };
}

describe("an upload card's file", () => {
	it("goes up public, to Builder's uploads, and comes back as an image or a video", async () => {
		const { upload, send, calls, events } = setup();
		const done = upload.start(file("clip.mp4", "video/mp4"));
		expect(upload.uploading.value).toBe(true);
		expect(events.onStart).toHaveBeenCalledOnce();
		expect(calls[0].options).toMatchObject({
			private: false,
			folder: "Home/Builder Uploads",
			upload_endpoint: "/api/method/builder.api.upload_builder_asset",
		});
		calls[0].resolve({ file_url: "/files/clip.mp4", file_name: "clip.mp4" });
		await done;
		expect(send).toHaveBeenCalledOnce();
		expect(events.onDone).toHaveBeenCalledWith({ url: "/files/clip.mp4", kind: "video", name: "clip.mp4" });
		expect(events.onSettle).toHaveBeenCalledOnce();
		expect(upload.uploading.value).toBe(false);
	});

	it("is refused before sending when it isn't media or is too big, leaving the last upload alone", async () => {
		const { upload, send, events } = setup();
		await upload.start(file("notes.pdf", "application/pdf"));
		expect(upload.error.value).toBe("notes.pdf isn't an image or a video.");
		await upload.start(file("long.mp4", "video/mp4", 40 * MB));
		expect(upload.error.value).toBe("long.mp4 is 40 MB; the limit is 25 MB.");
		expect(upload.canRetry.value).toBe(false);
		expect(send).not.toHaveBeenCalled();
		expect(events.onStart).not.toHaveBeenCalled();
	});

	it("says why it failed, ends the upload, and can be sent again", async () => {
		const { upload, calls, events } = setup();
		const photo = file("hero.jpg", "image/jpeg");
		const first = upload.start(photo);
		calls[0].reject({ kind: "server", status: 502, messages: [], message: "Upload failed" });
		await first;
		expect(upload.uploading.value).toBe(false);
		expect(upload.error.value).toBe("The server couldn't save the file (error 502). Try again in a moment.");
		expect(upload.canRetry.value).toBe(true);
		expect(events.onSettle).toHaveBeenCalledOnce();

		const second = upload.retry();
		expect(upload.error.value).toBe("");
		calls[1].resolve({ file_url: "/files/hero.jpg" });
		await second;
		expect(events.onDone).toHaveBeenCalledWith({ url: "/files/hero.jpg", kind: "image", name: "hero.jpg" });
	});

	it("fails when the server answers 200 with something other than the file", async () => {
		const { upload, calls, events } = setup();
		const done = upload.start(file("hero.jpg", "image/jpeg"));
		calls[0].resolve("<html>Bad gateway</html>");
		await done;
		expect(events.onDone).not.toHaveBeenCalled();
		expect(upload.error.value).toBe("The server didn't send the file back. Try again.");
	});

	it("can be cancelled when it stalls, and a late answer then changes nothing", async () => {
		const { upload, calls, events } = setup();
		const done = upload.start(file("clip.mp4", "video/mp4"));
		const signal: AbortSignal = calls[0].options.signal;
		upload.cancel();
		expect(signal.aborted).toBe(true);
		expect(upload.uploading.value).toBe(false);
		expect(events.onSettle).toHaveBeenCalledOnce();

		calls[0].resolve({ file_url: "/files/clip.mp4" });
		await done;
		expect(events.onDone).not.toHaveBeenCalled();
		expect(events.onSettle).toHaveBeenCalledOnce();
		expect(upload.error.value).toBe("");
	});
});
