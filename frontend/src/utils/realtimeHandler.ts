import { Socket } from "socket.io-client";
import { editorDemo } from "./editorDemo";
import { createSocket } from "./socket";

// How long to wait before each new try once socket.io has given up on a reconnect; the last repeats.
export const RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10000, 30000];

/** Told of each connect, and whether it is a reconnect: events sent while the socket was down are lost. */
type ConnectListener = (reconnected: boolean) => void;

export default class RealTimeHandler {
	open_docs: Set<string>;
	socket: Socket | null;
	subscribing: boolean;
	private connects = 0;
	private refusedReconnects = 0;
	private reconnectTimer: ReturnType<typeof setTimeout> | undefined;
	private readonly connectListeners = new Set<ConnectListener>();
	constructor() {
		this.open_docs = new Set();
		// the editor demo may not open connections, and has no one to collaborate with
		this.socket = editorDemo ? null : createSocket();
		this.subscribing = false;
		if (this.socket) this.keepConnected(this.socket);
	}

	/** socket.io retries a dropped connection by itself, but gives up on one the server's middleware
	 * refused (as it does while the bench restarts), and the editor would hear nothing more until a
	 * reload. Keep trying, ever less often. */
	private keepConnected(socket: Socket) {
		socket.on("connect", () => {
			this.connects++;
			this.refusedReconnects = 0;
			clearTimeout(this.reconnectTimer);
			this.connectListeners.forEach((listener) => listener(this.connects > 1));
		});
		socket.on("connect_error", () => {
			if (socket.active) return;
			const delays = RECONNECT_DELAYS_MS;
			const delay = delays[Math.min(this.refusedReconnects++, delays.length - 1)];
			clearTimeout(this.reconnectTimer);
			this.reconnectTimer = setTimeout(() => socket.connect(), delay);
		});
	}

	onConnect(listener: ConnectListener) {
		this.connectListeners.add(listener);
	}

	offConnect(listener: ConnectListener) {
		this.connectListeners.delete(listener);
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

	doctype_subscribe(doctype: string) {
		if (this.subscribing) {
			return;
		}
		this.subscribing = true;
		this.emit("doctype_subscribe", doctype);
		setTimeout(() => {
			this.subscribing = false;
		}, 1000);
	}

	doctype_unsubscribe(doctype: string) {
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
