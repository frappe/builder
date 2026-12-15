import { Socket } from "socket.io-client";
import { editorDemo } from "./editorDemo";
import { createSocket } from "./socket";

export default class RealTimeHandler {
	open_docs: Set<string>;
	open_doctypes: Set<string>;
	socket: Socket | null;
	subscribing: boolean;
	constructor() {
		this.open_docs = new Set();
		this.open_doctypes = new Set();
		// the editor demo may not open connections, and has no one to collaborate with
		this.socket = editorDemo ? null : createSocket();
		this.subscribing = false;
	}

	on(event: string, callback: (...args: any[]) => void) {
		if (this.socket) {
			this.socket.on(event, callback);
		}
	}

	off(event: string, callback: (...args: any[]) => void) {
		if (this.socket) {
			this.socket.off(event, callback);
		}
	}

	emit(event: string, ...args: any[]) {
		this.socket?.emit(event, ...args);
	}

	// not throttled with doc_subscribe: a doctype subscription made in the same second as a
	// doc subscription would be dropped, and its list_update events never arrive
	doctype_subscribe(doctype: string) {
		if (this.open_doctypes.has(doctype)) {
			return;
		}
		this.open_doctypes.add(doctype);
		this.emit("doctype_subscribe", doctype);
	}

	doctype_unsubscribe(doctype: string) {
		this.open_doctypes.delete(doctype);
		this.emit("doctype_unsubscribe", doctype);
	}

	doc_subscribe(doctype: string, docname: string) {
		if (this.subscribing) {
			return;
		}
		if (this.open_docs.has(`${doctype}:${docname}`)) {
			return;
		}

		this.subscribing = true;

		// throttle to 1 per sec
		setTimeout(() => {
			this.subscribing = false;
		}, 1000);

		this.emit("doc_subscribe", doctype, docname);
		this.open_docs.add(`${doctype}:${docname}`);
	}
	doc_unsubscribe(doctype: string, docname: string) {
		this.emit("doc_unsubscribe", doctype, docname);
		return this.open_docs.delete(`${doctype}:${docname}`);
	}
	doc_open(doctype: string, docname: string) {
		this.emit("doc_open", doctype, docname);
	}
	doc_close(doctype: string, docname: string) {
		this.emit("doc_close", doctype, docname);
	}
	publish(event: string, message: any) {
		if (this.socket) {
			this.emit(event, message);
		}
	}
}
