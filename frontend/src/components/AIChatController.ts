import type Block from "@/block";
import builderTokens from "@/data/builderToken";
import { type AIChatHandlers, attachAIChatListeners, detachAIChatListeners } from "@/components/ai/realtime";
import { type AffectedItems, type PageCanvas, ToolDispatcher } from "@/components/ai/toolDispatch";
import { type Credits, creditsFor } from "@/components/ai/commands/shared";
import { contextUsageOf } from "@/components/ai/contextUsage";
import { ChatAttachments, sentDocuments, sentImages } from "@/components/ai/attachments";
import { ChatScroll } from "@/components/ai/chatScroll";
import type { BuildPage } from "@/components/ai/pageChanges";
import type { AIProvider, AITurnRequest, AITurnStep, ChatMessage, TurnStatus } from "@/components/ai/types";
import {
	decide,
	LOST_TURN_GRACE_MS,
	stopsChecking,
	TURN_SILENCE_MS,
	type TurnCheckReason,
} from "@/components/ai/turnCheck";
import { buildLocalMessage } from "@/components/ai/blockFields";
import type BuilderCanvas from "@/components/BuilderCanvas.vue";
import useBuilderStore from "@/stores/builderStore";
import useCanvasStore from "@/stores/canvasStore";
import usePageStore from "@/stores/pageStore";
import { confirm, getErrorMessage } from "@/utils/helpers";
import { useBuilderToken } from "@/utils/useBuilderToken";
import { until, useLocalStorage } from "@vueuse/core";
import { createResource, toast } from "frappe-ui";
import { computed, inject, nextTick, ref, shallowRef, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

/**
 * Orchestrates the Builder AI chat: holds UI state, sends each user turn to the
 * single `builder.ai.api.run` endpoint, and reacts to the `ai_chat_*` realtime
 * events. Block-tree mutation lives in ToolDispatcher; YAML parsing in ./ai/yaml.
 */
export class AIChatController {
	private readonly builderStore = useBuilderStore();
	private readonly canvasStore = useCanvasStore();
	private readonly pageStore = usePageStore();
	private readonly route = useRoute();
	private readonly router = useRouter();
	/** The chat to carry on with on the page being opened from it. */
	private carriedSessionId = "";
	// Bob edits the page, so everything lands here even while a component is open
	private readonly pageCanvas: PageCanvas = inject(
		"pageCanvas",
		shallowRef<InstanceType<typeof BuilderCanvas> | null>(null),
	);
	private readonly dispatcher: ToolDispatcher;

	readonly prompt = ref("");
	readonly progressMessage = ref("");
	readonly isSubmitting = ref(false);
	readonly isCancelling = ref(false); // true between clicking stop and the backend's cancelled event
	readonly scroll = new ChatScroll();

	readonly attachments = new ChatAttachments();
	readonly isDragging = ref(false);

	readonly sessionId = ref("");
	readonly messages = ref<ChatMessage[]>([]);
	readonly contextUsage = computed(() =>
		contextUsageOf(this.messages.value.findLast((m) => m.metadata?.debug)?.metadata?.debug),
	);
	readonly isLoadingSession = ref(false);
	// the page whose chat last finished loading: a turn started before that load lands is wiped by it
	private readonly loadedChatPage = ref("");
	// only the newest load may commit; older responses are stale
	private loadSessionEpoch = 0;
	// target of the newest in-flight load; refreshes follow it, not the current session
	private pendingSessionId: string | null = null;
	// orders the user's session choices (switch/new/delete); refreshes don't count
	private sessionIntentEpoch = 0;
	// turns started from this panel; liveSend is the one whose run call is still out
	private turnCount = 0;
	private liveSend = 0;
	// a blank chat can't tell its own turn's events from another chat's until run
	// names the session it created, so they wait here and replay once it does
	private heldEvents: Array<() => void> = [];
	private cancelOnceKnown = false;
	// both outlive their turn, so a new turn clears them before they can touch it
	private completeTimer: ReturnType<typeof setTimeout> | undefined;
	private cancelWatchdog: ReturnType<typeof setTimeout> | undefined;
	// A chat may miss its turn's events (a dropped socket, a tab in the background), so it asks
	// where the turn is (checkTurn) on a reconnect, when the tab comes back, and after
	// TURN_SILENCE_MS without one.
	private silenceTimer: ReturnType<typeof setTimeout> | undefined;
	private lostTurnTimer: ReturnType<typeof setTimeout> | undefined;
	// end events this chat has taken, so a check can tell whether one landed while it waited
	private turnEnds = 0;
	// sessions turn_status can't answer for (a server from before it), never asked again
	private readonly uncheckedSessions = new Set<string>();

	private invalidateSessionLoads() {
		this.loadSessionEpoch++;
		this.pendingSessionId = null;
		this.isLoadingSession.value = false;
	}
	// This page's chat sessions (most recent first) — the panel's session switcher.
	readonly sessions = ref<Array<{ name: string; title: string | null }>>([]);
	readonly availableModels = ref<AIProvider[]>([]);
	readonly selectedModel = useLocalStorage("ai-selected-model", "");
	readonly selectedEffort = useLocalStorage("ai-thinking-effort", "");

	/** While a build stream owns this page's canvas, the editor's autosave stands
	 * down — persisting the partial preview is how a mid-build refresh (or an
	 * off-target render) corrupts the draft. The server saves the real result. */
	private buildQuietTimer: ReturnType<typeof setTimeout> | null = null;

	private beginCanvasBuild() {
		this.builderStore.aiBuildingCanvas = true;
		if (this.buildQuietTimer) clearTimeout(this.buildQuietTimer);
		// If the run dies without a complete event, release the canvas and resync
		// the draft from the server so the user isn't left editing a dead preview.
		this.buildQuietTimer = setTimeout(() => this.endCanvasBuild(true), 45000);
	}

	private endCanvasBuild(resyncDraft = false) {
		if (this.buildQuietTimer) {
			clearTimeout(this.buildQuietTimer);
			this.buildQuietTimer = null;
		}
		if (!this.builderStore.aiBuildingCanvas) return;
		this.builderStore.aiBuildingCanvas = false;
		if (resyncDraft && this.pageId.value && this.pageId.value !== "new") {
			this.pageStore.setPage(this.pageId.value, false);
		}
	}

	/** Accept one preview frame: the server expands the page written so far and
	 * sends the whole tree, so a missed frame needs no replay. */
	private acceptPageFrame(blocks: BlockOptions[] | undefined): void {
		if (!blocks?.length) return;
		this.beginCanvasBuild();
		this.previewUnconfirmed = true;
		this.previewBlocks.value = blocks;
		this.scheduleStreamRender();
	}

	/** A mid-build page load: show the server's latest preview frame so the canvas
	 * shows the live build, not the stale draft. */
	private async syncActiveBuild() {
		const pid = this.pageId.value;
		if (!pid || pid === "new") return;
		const build: any = await createResource({ url: "builder.ai.api.get_active_build" })
			.submit({ page_id: pid })
			.catch(() => null);
		if (this.pageId.value !== pid) return;
		this.acceptPageFrame(build?.blocks);
	}

	// Compact display line for a card-composed reply (set by selectOption).
	private pendingDisplayText: string | null = null;

	private readonly previewBlocks = ref<BlockOptions[] | null>(null); // latest kind="page_blocks" frame
	// True while the canvas shows a streamed preview that no authoritative
	// tool_batch has replaced — if the turn ends in that state (failed generation,
	// cancel), the preview is dead weight and the canvas must resync to the draft.
	private previewUnconfirmed = false;
	private readonly summaryContent = ref(""); // accumulates summary chunks
	/** The in-flight turn's timeline, mirrored onto the pending message as it grows. */
	private readonly liveSteps = ref<AITurnStep[]>([]);
	private readonly pendingAssistantId = ref<string | null>(null);
	// Preview re-render is throttled: rebuilding the whole block tree per frame pegs
	// the CPU. The final generate_page op re-applies the authoritative tree, so this
	// preview can render at a coarse cadence.
	private static readonly STREAM_RENDER_MS = 200;
	// a page, its chat and the model list load in a few seconds; past this the user has moved on
	private static readonly REQUESTED_TURN_WAIT_MS = 60000;
	private streamRenderTimer: ReturnType<typeof setTimeout> | null = null;
	private lastStreamRenderAt = 0;

	readonly pageId = computed(() => this.route.params.pageId as string);
	readonly isUnsavedPage = computed(() => !this.pageId.value || this.pageId.value === "new");
	// Every enabled provider's models, in the order the registry returns them —
	// which providers exist is site configuration (Builder AI Provider), not a
	// fixed list, so the picker must not name one.
	readonly currentProviderModels = computed(() => this.availableModels.value.flatMap((p) => p.models || []));
	readonly selectedBlocks = computed<Block[]>(
		() => (this.canvasStore.activeCanvas?.selectedBlocks || []) as Block[],
	);
	/** Blocks the user explicitly attached to the next message — canvas selection
	 * by itself sends nothing. */
	readonly attachedBlocks = ref<{ id: string; label: string }[]>([]);
	/** Currently selected canvas blocks not yet attached — what the "+" chip offers. */
	readonly attachableBlocks = computed<Block[]>(() => {
		const attached = new Set(this.attachedBlocks.value.map((b) => b.id));
		return this.selectedBlocks.value.filter((b) => b.blockId && !attached.has(b.blockId));
	});

	attachSelection = () => {
		for (const block of this.attachableBlocks.value) {
			this.attachedBlocks.value.push({
				id: block.blockId,
				label: block.getBlockDescription?.() || block.blockName || block.element || "block",
			});
		}
	};

	detachBlock = (id: string) => {
		this.attachedBlocks.value = this.attachedBlocks.value.filter((b) => b.id !== id);
	};
	readonly modelLabel = computed(
		() =>
			this.currentProviderModels.value.find((m) => m.name === this.selectedModel.value)?.label ||
			"Select model",
	);
	/** The provider of the picked model, when it is a gateway that can report credits. */
	readonly selectedGateway = computed(
		() =>
			this.availableModels.value.find((group) =>
				group.models.some((m) => m.name === this.selectedModel.value && m.gateway),
			)?.provider,
	);
	readonly credits = ref<Credits | null>(null);
	refreshCredits = async () => {
		const provider = this.selectedGateway.value;
		const found = provider ? (await creditsFor([provider]))[provider] : null;
		if (provider === this.selectedGateway.value) this.credits.value = found;
	};
	readonly isVisionModel = computed(
		() => this.currentProviderModels.value.find((m) => m.name === this.selectedModel.value)?.vision ?? false,
	);
	/** The picked model has no key behind it, so sending would only produce a server
	 * error. Per-model, not per-site: with two providers configured, one can be
	 * keyless while the site as a whole looks set up. */
	readonly selectedModelUnusable = computed(() => {
		const model = this.currentProviderModels.value.find((m) => m.name === this.selectedModel.value);
		return !!model && model.ready === false;
	});
	/** A turn saves the canvas first, and with a component open on the canvas that
	 * would write the component over the page draft. */
	readonly isEditingPage = computed(() => this.canvasStore.editingMode === "page");
	readonly canSubmit = computed(
		() =>
			!!this.prompt.value.trim() &&
			!this.isSubmitting.value &&
			!this.attachments.reading.value &&
			this.isEditingPage.value &&
			!!this.selectedModel.value &&
			!this.selectedModelUnusable.value,
	);

	/** A turn could start now on the open page as if typed in: the page and its chat have loaded,
	 * and the picked model is on offer with a key behind it. */
	private readonly canStartTurn = computed(
		() =>
			!this.isUnsavedPage.value &&
			this.pageStore.activePage?.name === this.pageId.value &&
			!this.pageStore.settingPage &&
			this.loadedChatPage.value === this.pageId.value &&
			!this.isLoadingSession.value &&
			!this.isSubmitting.value &&
			this.isEditingPage.value &&
			this.currentProviderModels.value.some((m) => m.name === this.selectedModel.value && m.ready !== false),
	);

	constructor() {
		this.dispatcher = new ToolDispatcher(this.pageStore, this.pageCanvas);

		watch(
			this.currentProviderModels,
			(models) => {
				const isValid = models.some((m) => m.name === this.selectedModel.value);
				if (models.length && (!this.selectedModel.value || !isValid)) {
					this.selectedModel.value = (models.find((m) => m.default) ?? models[0]).name;
				}
			},
			{ immediate: true },
		);
		watch(this.selectedGateway, this.refreshCredits, { immediate: true });
		// a finished turn has spent some of the balance
		watch(this.isSubmitting, (submitting) => submitting || this.refreshCredits());
		watch(this.isSubmitting, (submitting) => (submitting ? this.armSilence() : this.stopTurnChecks()));

		watch(this.pageId, async (newPageId, oldPageId) => {
			if (oldPageId) detachAIChatListeners(this.builderStore.realtime, oldPageId, this.handlers);
			if (!newPageId) return;
			attachAIChatListeners(this.builderStore.realtime, newPageId, this.handlers);
			this.resetTransientState();
			// A page switch starts from that page's own chats, unless it was opened from
			// this chat (a page Bob changed), which then goes on there.
			const carried = this.carriedSessionId;
			this.carriedSessionId = "";
			this.sessionIntentEpoch++;
			this.invalidateSessionLoads();
			this.sessionId.value = "";
			this.sessions.value = [];
			this.messages.value = [];
			if (newPageId === "new") return;
			await this.loadSession(carried || undefined);
			// A build may be mid-stream on this page (opened from another chat's link,
			// or a refresh mid-generation): replay the buffered stream as live preview.
			this.syncActiveBuild();
		});

		// loadSession and loadModels stand down until AI is known to be on — but that
		// answer only arrives once ai_setup_state (and Builder Settings) resolve, which
		// is AFTER mount runs. Without this retry the very first load bails and never
		// comes back, so the panel settles on an empty "New chat" with the real
		// conversation still sitting in the database and no history to switch to.
		// ai_setup_state also connects the site's Frappe Cloud key, so models read
		// before it answers would miss that provider.
		watch(
			() => this.builderStore.isAIEnabled,
			(enabled) => {
				if (!enabled) return;
				this.loadModels();
				if (!this.sessionId.value) this.loadSession();
			},
		);
	}

	private get handlers(): AIChatHandlers {
		return {
			onProgress: this.onProgress,
			onStream: this.onStream,
			onToolBatch: this.onToolBatch,
			onClarify: this.onClarify,
			onComplete: this.onComplete,
			onError: this.onError,
			onStep: this.onStep,
			onRefetch: this.onRefetch,
			onNote: this.onNote,
		};
	}

	resetTransientState() {
		this.clearStreamRenderTimer();
		this.clearTurnTimers();
		this.stopTurnChecks();
		this.liveSend = 0;
		this.heldEvents = [];
		this.cancelOnceKnown = false;
		this.endCanvasBuild();
		this.progressMessage.value = "";
		this.previewBlocks.value = null;
		this.summaryContent.value = "";
		this.liveSteps.value = [];
		this.pendingAssistantId.value = null;
		this.dispatcher.reset();
		this.isSubmitting.value = false;
		this.isCancelling.value = false;
		this.releaseNotes(false);
	}

	private clearTurnTimers() {
		clearTimeout(this.completeTimer);
		clearTimeout(this.cancelWatchdog);
	}

	/** Throttle the streaming canvas preview: render at most every STREAM_RENDER_MS
	 * (leading + trailing) instead of re-parsing/rebuilding the whole tree per chunk. */
	private scheduleStreamRender() {
		const elapsed = Date.now() - this.lastStreamRenderAt;
		if (elapsed >= AIChatController.STREAM_RENDER_MS) {
			this.flushStreamRender();
		} else if (this.streamRenderTimer === null) {
			this.streamRenderTimer = setTimeout(
				() => this.flushStreamRender(),
				AIChatController.STREAM_RENDER_MS - elapsed,
			);
		}
	}

	private flushStreamRender() {
		this.clearStreamRenderTimer();
		this.lastStreamRenderAt = Date.now();
		try {
			if (this.previewBlocks.value) this.dispatcher.applyPreview(this.previewBlocks.value[0]);
			nextTick(() => this.pageCanvas.value?.followBuildEdge());
		} catch {}
	}

	private clearStreamRenderTimer() {
		if (this.streamRenderTimer !== null) {
			clearTimeout(this.streamRenderTimer);
			this.streamRenderTimer = null;
		}
	}

	private replacePendingAssistant(content: string, metadata: Record<string, any> = {}) {
		if (!this.pendingAssistantId.value) return;
		const index = this.messages.value.findIndex((m) => m.id === this.pendingAssistantId.value);
		if (index === -1) return;
		this.messages.value[index] = {
			...this.messages.value[index],
			content,
			metadata: { ...this.messages.value[index].metadata, ...metadata },
		};
	}

	/** Load a chat session: the given one, else the current one, else the page's
	 * most recently used, or a blank chat when there is none. A page can hold
	 * several parallel sessions; see switchSession/newSession. */
	async loadSession(sessionId?: string) {
		if (!this.pageId.value || !this.builderStore.isAIEnabled || this.isUnsavedPage.value) return;
		const target = sessionId || this.pendingSessionId || this.sessionId.value || undefined;
		const epoch = ++this.loadSessionEpoch;
		const pageId = this.pageId.value;
		this.pendingSessionId = target ?? null;
		this.isLoadingSession.value = true;
		try {
			const result = await createResource({
				url: "builder.ai.api.get_ai_session",
				makeParams: () => ({
					page_id: pageId,
					model: this.selectedModel.value,
					session_id: target,
				}),
			}).submit();
			if (epoch !== this.loadSessionEpoch || this.pageId.value !== pageId) return;
			const session = result as {
				session_id: string;
				page_id?: string;
				messages: ChatMessage[];
				is_running?: boolean;
				turn?: TurnStatus | null;
			};
			// a chat being opened starts at its latest; a refresh keeps the reader's place
			const opened = session.session_id !== this.sessionId.value;
			this.sessionId.value = session.session_id;
			this.loadedChatPage.value = pageId;
			this.messages.value = (session.messages || []).map(
				(m) => ({ ...m, role: m.role === "user" ? "user" : "assistant" }) as ChatMessage,
			);
			// a queued or running turn, with its steps so far; a server from before `turn` says is_running
			const turn: TurnStatus | null =
				session.turn ?? (session.is_running ? { state: "running", steps: [] } : null);
			// a turn running from another page reports there, so this one can't follow it
			if (turn && session.page_id === pageId) {
				this.beginResumedTurn();
				this.seedSteps(turn.steps);
			}
			if (opened) this.scroll.toLatest();
			else this.scroll.follow();
			this.loadSessions();
		} finally {
			if (epoch === this.loadSessionEpoch) {
				this.isLoadingSession.value = false;
				this.pendingSessionId = null;
			}
		}
	}

	/** Refresh the session-switcher list (fire-and-forget; the panel renders it). */
	loadSessions = async () => {
		if (!this.pageId.value || this.isUnsavedPage.value) return;
		const pageId = this.pageId.value;
		const rows = await createResource({ url: "builder.ai.api.list_page_ai_sessions" })
			.submit({ page_id: pageId })
			.catch(() => null);
		if (rows && this.pageId.value === pageId)
			this.sessions.value = rows as Array<{ name: string; title: string | null }>;
	};

	switchSession = async (sessionId: string) => {
		// reselecting the current chat is a no-op only when nothing else is pending
		if (!sessionId || (sessionId === this.sessionId.value && !this.pendingSessionId)) return;
		this.sessionIntentEpoch++;
		this.resetTransientState();
		await this.loadSession(sessionId);
		this.scroll.toLatest();
	};

	/** A blank chat. The server only creates its session with the first message. */
	newSession = () => {
		if (!this.pageId.value || this.isUnsavedPage.value) return;
		this.sessionIntentEpoch++;
		this.invalidateSessionLoads();
		this.resetTransientState();
		this.sessionId.value = "";
		this.messages.value = [];
	};

	deleteSession = async () => {
		if (!this.sessionId.value) return;
		if (!(await confirm("Delete this chat? Its messages are removed; the page itself is untouched."))) return;
		const intent = ++this.sessionIntentEpoch;
		const pageId = this.pageId.value;
		await createResource({ url: "builder.ai.api.delete_ai_session" })
			.submit({ session_id: this.sessionId.value })
			.catch(() => null);
		if (intent !== this.sessionIntentEpoch || this.pageId.value !== pageId) return;
		this.resetTransientState();
		this.sessionId.value = "";
		await this.loadSession(); // falls back to the next most recent (or a blank chat)
	};

	/** Files dropped, pasted or picked into the composer. Every model reads documents; only a vision
	 * model takes images and video. */
	attachFiles = (files: File[]) => {
		if (!files.length) return;
		this.attachments.add(files, { vision: this.isVisionModel.value, model: this.modelLabel.value });
	};

	// --- realtime handlers ------------------------------------------------

	/** All events on this page's channel carry the session that produced them.
	 * With parallel sessions, chat-UI events from a session the user isn't
	 * viewing must not touch this view (canvas ops in onToolBatch still apply —
	 * the canvas is page-level, not session-level). */
	private isForeignSession(data: { session_id?: string }): boolean {
		if (!data.session_id) return false;
		return data.session_id !== this.sessionId.value;
	}

	private holdUntilSessionKnown(data: { session_id?: string }, replay: () => void): boolean {
		if (!data.session_id || this.sessionId.value || !this.liveSend) return false;
		this.heldEvents.push(replay);
		return true;
	}

	private replayHeldEvents() {
		this.heldEvents.splice(0).forEach((replay) => replay());
		if (!this.cancelOnceKnown) return;
		this.cancelOnceKnown = false;
		this.cancel();
	}

	/** The turn's headline status ("Thinking with Claude Sonnet 5"), for the panel
	 * header only. What the turn is DOING belongs to the timeline now — writing it
	 * into the bubble as well just says the same thing twice. */
	onProgress = (data: { message?: string; session_id?: string }) => {
		if (this.holdUntilSessionKnown(data, () => this.onProgress(data))) return;
		if (this.isForeignSession(data)) return;
		this.ensureTurnBubble();
		this.isSubmitting.value = true;
		this.armSilence();
		this.progressMessage.value = data.message || this.progressMessage.value;
	};

	/** A turn the server started by itself (the next approved page to build) has no
	 * bubble yet, and the last one's was replaced by its session reload. */
	private ensureTurnBubble() {
		const id = this.pendingAssistantId.value;
		if (id && this.messages.value.some((m) => m.id === id)) return;
		this.beginResumedTurn();
	}

	/** One timeline entry, upserted by id: the model thinking, a tool running, or the
	 * narration it wrote before moving on. A "text" step is also the signal that the
	 * round is over — whatever has been streaming becomes part of the timeline and the
	 * live answer resets for the next round. */
	onStep = (data: AITurnStep & { session_id?: string }) => {
		if (this.holdUntilSessionKnown(data, () => this.onStep(data))) return;
		if (this.isForeignSession(data) || typeof data.id !== "number") return;
		this.ensureTurnBubble();
		this.isSubmitting.value = true;
		this.armSilence();
		const { session_id, page_id, build_page, ...step } = data as Record<string, any>;
		if (build_page) this.markBuildTurn(build_page);
		if (step.kind === "text") this.summaryContent.value = "";
		const index = this.liveSteps.value.findIndex((s) => s.id === step.id);
		if (index === -1) this.liveSteps.value.push(step as AITurnStep);
		else this.liveSteps.value[index] = { ...this.liveSteps.value[index], ...step };
		if (step.kind === "tool" && step.summary && step.status === "running") {
			this.progressMessage.value = step.summary;
		}
		this.syncPendingSteps();
		this.scroll.follow();
	};

	/** A turn building another page names it on every event; the chat shows that
	 * turn as one line about the page. */
	private markBuildTurn(page: BuildPage) {
		const message = this.messages.value.find((m) => m.id === this.pendingAssistantId.value);
		if (message && !message.metadata?.buildPage) message.metadata = { ...message.metadata, buildPage: page };
	}

	/** Open a page from the chat, carrying the chat on there. */
	openPage = (pageId: string) => {
		if (!pageId || pageId === this.pageId.value) return;
		this.carriedSessionId = this.sessionId.value;
		this.router.push({ name: "builder", params: { pageId } });
	};

	/** Mirror the live timeline (and whatever is streaming) onto the pending message,
	 * so the renderer only ever reads a message — live and reloaded turns take the
	 * exact same path. */
	private syncPendingSteps() {
		this.replacePendingAssistant(this.summaryContent.value || "", {
			status: "running",
			steps: [...this.liveSteps.value],
		});
	}

	/** Canvas events name the page they change; this canvas only takes its own. */
	private isOtherPage(data: { page_id?: string }): boolean {
		return !!data.page_id && data.page_id !== this.pageId.value;
	}

	onStream = (data: {
		chunk?: string;
		kind?: string;
		session_id?: string;
		page_id?: string;
		blocks?: BlockOptions[];
		replace?: boolean;
	}) => {
		if (!data.chunk && !data.replace && !data.blocks) return;
		if (data.kind === "page_blocks" && this.isOtherPage(data)) return;
		if (this.holdUntilSessionKnown(data, () => this.onStream(data))) return;
		if (this.isForeignSession(data)) {
			// Another chat on this page is generating: the canvas is page-level, so
			// paint its preview, but keep its chat text out of this session.
			if (data.kind === "page_blocks") this.acceptPageFrame(data.blocks);
			return;
		}
		this.isSubmitting.value = true;
		this.armSilence();
		if (data.kind === "page_blocks") {
			this.acceptPageFrame(data.blocks);
			return;
		}
		if (data.kind === "reasoning") {
			// Reasoning belongs to the thinking step that is currently open.
			const thinking = [...this.liveSteps.value].reverse().find((s) => s.kind === "thinking");
			if (thinking) thinking.text = (thinking.text || "") + data.chunk;
			return;
		}
		// `replace` means the server is correcting what it already sent (a guard
		// rewrote the summary, or a retry is re-sending the round).
		this.summaryContent.value = data.replace ? data.chunk || "" : this.summaryContent.value + data.chunk;
		this.syncPendingSteps();
		this.scroll.follow();
	};

	/** A server tool changed state the canvas only loads at editor start. Refetch
	 * exactly what changed so mid-turn results render without a manual refresh:
	 * theme variables (var(--id) styles), the evaluated page data (repeater
	 * previews), or the page doc (route/meta). NOT session-scoped — this state is
	 * page/site-level, so any chat's turn should refresh it. */
	onRefetch = async (data: { resources?: string[] }) => {
		const resources = data.resources || [];
		if (resources.includes("variables")) {
			builderTokens.reload();
			useBuilderToken().clearTokenHistory();
		}
		if (resources.includes("page_data") || resources.includes("page")) {
			const pageId = this.pageId.value;
			const pageLoadToken = this.pageStore.pageLoadToken;
			const page = await this.pageStore.fetchActivePage(pageId).catch(() => null);
			// another page may have opened meanwhile, and its canvas autosaves to activePage
			if (pageLoadToken !== this.pageStore.pageLoadToken || this.pageStore.selectedPage !== pageId) return;
			if (page) {
				this.pageStore.activePage = page;
				if (resources.includes("page_data")) await this.pageStore.setPageData(page);
			}
		}
	};

	onToolBatch = (data: {
		session_id?: string;
		page_id?: string;
		operations?: Array<{ tool_name: string; args: Record<string, any> }>;
	}) => {
		if (this.isOtherPage(data)) return;
		// Cancel any pending throttled stream render so it can't fire AFTER and clobber
		// the authoritative apply below with stale partial YAML.
		this.clearStreamRenderTimer();
		const operations = data.operations;
		if (!operations?.length) return;
		this.previewUnconfirmed = false;
		// another chat's turn still edits this page, but its changes aren't this chat's;
		// until run names this send's session, record aside and decide once it does
		const aside: AffectedItems = { blocks: [], scripts: [] };
		const undecided = this.holdUntilSessionKnown(data, () => {
			if (!this.isForeignSession(data)) this.dispatcher.mergeAffected(aside);
		});
		const ownTurn = !undecided && !this.isForeignSession(data);
		if (ownTurn) this.armSilence();
		this.applyServerEdit(() => {
			for (const op of operations) {
				// before apply: a removed block can't be named afterwards
				if (ownTurn) this.dispatcher.trackAffectedItem(op.tool_name, op.args);
				else if (undecided) this.dispatcher.trackAffectedItem(op.tool_name, op.args, aside);
				try {
					this.dispatcher.applyToolOperation(op.tool_name, op.args);
				} catch (e) {
					console.warn(`[AI agent] tool "${op.tool_name}" failed:`, e);
				}
			}
		});
		const followId = this.followTargetIn(operations);
		if (followId) nextTick(() => this.pageCanvas.value?.followBlock(followId));
		// Don't overwrite the bubble with a static "Applying N changes…" — the loop emits
		// a per-round progress note (the model's words, or a "Updated N blocks" summary)
		// right after each batch, which is what the user actually sees update.
		this.scroll.follow();
	};

	/** Mirror edits the server already saved. Autosave stands down so the client
	 * copy can't land as the last write, and the batch is one undo step: Vue's deep
	 * watchers fire after `apply` returns, so both resume on the next tick (which is
	 * also why history.batch(), resuming synchronously, would leave an empty step). */
	private applyServerEdit(apply: () => void) {
		this.builderStore.aiEditEpoch++;
		const pauseId = this.pageCanvas.value?.history?.pause();
		const wasQuiet = this.builderStore.aiBuildingCanvas;
		this.builderStore.aiBuildingCanvas = true;
		try {
			apply();
		} finally {
			nextTick(() => {
				// a whole-tree op rebuilt the history, and the new one ignores this id
				if (pauseId) this.pageCanvas.value?.history?.resume(pauseId, true);
				if (!wasQuiet) this.builderStore.aiBuildingCanvas = false;
			});
		}
	}

	/** The batch's last touched block, for the canvas to pan into view. Whole-tree
	 * rewrites (generate_page/set_page_blocks) have no single locus; skip those. */
	private followTargetIn(operations: Array<{ tool_name: string; args: Record<string, any> }>) {
		for (let i = operations.length - 1; i >= 0; i--) {
			const { tool_name, args } = operations[i];
			if (tool_name === "add_block") {
				return ((args.block_json as Record<string, any>)?.blockId || args.parent_block_id) as string;
			}
			if (tool_name === "update_block" || tool_name === "move_block") return args.block_id as string;
		}
		return null;
	}

	onComplete = async (data: { message?: string; session_id?: string }) => {
		if (this.holdUntilSessionKnown(data, () => this.onComplete(data))) return;
		if (this.isForeignSession(data)) {
			// The other chat's build on this page finished; the authoritative
			// tool_batch already replaced the streamed preview.
			this.endCanvasBuild();
			return;
		}
		this.turnEnds++;
		this.clearStreamRenderTimer();
		this.endCanvasBuild(this.previewUnconfirmed);
		this.previewUnconfirmed = false;
		const wasCancelled = this.isCancelling.value;
		this.isSubmitting.value = false;
		this.isCancelling.value = false;
		this.progressMessage.value = data.message || "Done";
		// the session this turn belongs to; the user may switch chats mid-await below
		const completedSession = data.session_id || this.sessionId.value;

		const meta: Record<string, any> = { status: "complete" };
		if (this.dispatcher.pendingAffectedBlocks.value.length)
			meta.affectedBlocks = [...this.dispatcher.pendingAffectedBlocks.value];
		if (this.dispatcher.pendingAffectedScripts.value.length)
			meta.affectedScripts = [...this.dispatcher.pendingAffectedScripts.value];
		this.replacePendingAssistant(this.progressMessage.value, meta);
		this.previewBlocks.value = null;
		this.summaryContent.value = "";
		this.liveSteps.value = [];
		this.dispatcher.reset();

		const localMeta = { ...meta };
		if (completedSession && (localMeta.affectedBlocks?.length || localMeta.affectedScripts?.length)) {
			createResource({ url: "builder.ai.api.update_session_message_metadata" })
				.submit({ session_id: completedSession, metadata: localMeta })
				.catch(() => null);
		}

		const turn = this.turnCount;
		await this.loadSession();
		// a turn sent during the reload owns the chat's tail now
		if (turn !== this.turnCount) return;

		// Re-apply client-only metadata in case the server hasn't flushed it yet —
		// but only onto the turn's own session, not one switched to meanwhile.
		if (
			this.sessionId.value === completedSession &&
			(localMeta.affectedBlocks?.length || localMeta.affectedScripts?.length)
		) {
			// the turn's reply, not a confirm card it left after it
			const isReply = (m?: ChatMessage) => m?.role === "assistant" && m.metadata?.status !== "pending_action";
			let idx = this.messages.value.length - 1;
			while (idx >= 0 && !isReply(this.messages.value[idx])) idx--;
			if (idx >= 0) {
				this.messages.value[idx] = {
					...this.messages.value[idx],
					metadata: { ...this.messages.value[idx].metadata, ...localMeta },
				};
			}
		}

		this.scroll.follow();
		this.completeTimer = setTimeout(() => {
			this.progressMessage.value = "";
			this.pendingAssistantId.value = null;
		}, 1200);
		this.releaseNotes(!wasCancelled);
	};

	onError = async (data: { message?: string; session_id?: string }) => {
		if (this.holdUntilSessionKnown(data, () => this.onError(data))) return;
		if (this.isForeignSession(data)) return;
		this.turnEnds++;
		this.clearStreamRenderTimer();
		this.endCanvasBuild(this.previewUnconfirmed);
		this.previewUnconfirmed = false;
		this.isSubmitting.value = false;
		this.isCancelling.value = false;
		this.progressMessage.value = "";
		this.replacePendingAssistant(data.message || "Request failed", { status: "error" });
		this.previewBlocks.value = null;
		this.summaryContent.value = "";
		this.liveSteps.value = [];
		await this.loadSession();
		this.pendingAssistantId.value = null;
		this.releaseNotes(false);
	};

	/** The agent composed a UI card (present_ui) — one generic renderer (AIUISpec)
	 * draws it. Confirm-gated actions arrive as pending_action instead and keep
	 * their dedicated Apply/Skip card. */
	onClarify = async (data: {
		question?: string;
		ui?: Array<Record<string, any>>;
		pending_action?: { kind: string; payload: Record<string, any> };
		session_id?: string;
	}) => {
		if (this.holdUntilSessionKnown(data, () => this.onClarify(data))) return;
		if (this.isForeignSession(data)) return;
		this.turnEnds++;
		this.clearStreamRenderTimer();
		this.endCanvasBuild(this.previewUnconfirmed);
		this.previewUnconfirmed = false;
		this.isSubmitting.value = false;
		this.isCancelling.value = false;
		this.progressMessage.value = "";
		this.previewBlocks.value = null;
		this.summaryContent.value = "";
		this.liveSteps.value = [];

		if (data.pending_action) {
			this.replacePendingAssistant(data.question || "Confirm this change?", {
				status: "pending_action",
				kind: data.pending_action.kind,
				payload: data.pending_action.payload,
			});
		} else {
			this.replacePendingAssistant(data.question || "…", {
				status: "ui",
				text: data.question || "",
				ui: data.ui || [],
			});
		}
		this.pendingAssistantId.value = null;
		// Backend persists+commits clarify messages before emitting, so this is race-free.
		await this.loadSession();
		this.scroll.follow();
		this.releaseNotes(false);
	};

	// --- turn recovery ----------------------------------------------------

	/** (Re)start the wait for the running turn's next event. */
	private armSilence() {
		clearTimeout(this.silenceTimer);
		if (this.isSubmitting.value)
			this.silenceTimer = setTimeout(() => this.checkTurn("silence"), TURN_SILENCE_MS);
	}

	private stopTurnChecks() {
		clearTimeout(this.silenceTimer);
		clearTimeout(this.lostTurnTimer);
	}

	private onSocketConnect = (reconnected: boolean) => {
		if (reconnected) this.checkTurn("reconnect");
	};

	private onVisibilityChange = () => {
		if (document.visibilityState === "visible") this.checkTurn("visible");
	};

	/** Ask where the turn this chat shows as running is, when it may have missed its events, and catch up:
	 * see turnCheck.decide. The chat's own events stay the way a turn normally ends. */
	private checkTurn = async (reason: TurnCheckReason) => {
		const sessionId = this.sessionId.value;
		const pageId = this.pageId.value;
		if (!this.isSubmitting.value || !sessionId || this.uncheckedSessions.has(sessionId)) return;
		clearTimeout(this.silenceTimer);
		const turnCount = this.turnCount;
		const turnEnds = this.turnEnds;
		const turn = (await createResource({ url: "builder.ai.api.turn_status" })
			.submit({ session_id: sessionId, reason })
			.catch((error: unknown) => {
				if (stopsChecking(error)) this.uncheckedSessions.add(sessionId);
				return null;
			})) as TurnStatus | null;
		const current = () =>
			sessionId === this.sessionId.value && pageId === this.pageId.value && turnCount === this.turnCount;
		if (!current()) return;
		const act = (waitedMs: number) => {
			if (!turn || !current()) return;
			const submitting = this.isSubmitting.value;
			const sawTerminalSince = this.turnEnds !== turnEnds;
			const action = decide({ state: turn.state, reason, submitting, sawTerminalSince, waitedMs });
			if (action === "wait") {
				clearTimeout(this.lostTurnTimer);
				this.lostTurnTimer = setTimeout(() => act(LOST_TURN_GRACE_MS), LOST_TURN_GRACE_MS);
			} else if (action === "finish-lost") {
				this.finishLostTurn();
			} else if (action === "seed-steps" || action === "reload-canvas") {
				this.seedSteps(turn.steps);
				if (action === "reload-canvas") this.reloadCanvas();
			}
		};
		act(0);
		this.armSilence();
	};

	/** Fill in the timeline from the server's copy, upserted by id like onStep. A live step keeps the
	 * longer text: the server's copy of older reasoning is cut short. */
	private seedSteps(steps: AITurnStep[] = []) {
		if (!steps.length) return;
		for (const step of steps) {
			const index = this.liveSteps.value.findIndex((s) => s.id === step.id);
			if (index === -1) {
				this.liveSteps.value.push(step);
				continue;
			}
			const live = this.liveSteps.value[index];
			const longer = (live.text?.length ?? 0) > (step.text?.length ?? 0) ? { text: live.text } : {};
			this.liveSteps.value[index] = { ...live, ...step, ...longer };
		}
		this.liveSteps.value.sort((a, b) => a.id - b.id);
		this.syncPendingSteps();
	}

	/** The turn ended and the chat never heard: close it, then load the chat and the canvas as the
	 * server has them. */
	private async finishLostTurn() {
		const pageId = this.pageId.value;
		this.resetTransientState();
		const turnCount = this.turnCount;
		await this.loadSession();
		// a turn sent during the reload owns the chat now, and its own events bring the canvas along
		if (turnCount === this.turnCount) this.reloadCanvas(pageId);
	}

	/** Load the committed draft onto the canvas: ops sent while the socket was down never arrive, and
	 * the ops still to come apply to it all the same. */
	private reloadCanvas(pageId = this.pageId.value) {
		if (!pageId || pageId === "new" || pageId !== this.pageId.value) return;
		// not while a component is open in its editor: setPage would close it, unsaved edits and all
		if (!this.isEditingPage.value) return;
		this.pageStore.setPage(pageId, false);
	}

	// --- user actions -----------------------------------------------------

	/** Submit a reply composed by an agent UI card (option tap, action button,
	 * collected form values) as the user's next ordinary message. `display` is
	 * the compact line the chat shows instead of the full relay — the model
	 * still receives the full reply. Resolves with whether Bob accepted the turn. */
	selectOption = (option: string, display?: string) => {
		this.prompt.value = option;
		this.pendingDisplayText = display?.trim() || null;
		return this.submitPrompt();
	};

	/** Start the turn another screen asked for, once its page and chat have loaded here. A page
	 * that never gets there (left, or no usable model) gets what the user wrote in its composer.
	 * The screen that asked hears whether Bob accepted it. */
	startRequestedTurn = async (request: AITurnRequest) => {
		const opened = () => this.pageId.value === request.pageId;
		const ready = await until(() => opened() && this.canStartTurn.value).toBe(true, {
			timeout: AIChatController.REQUESTED_TURN_WAIT_MS,
		});
		if (!ready && opened() && !this.prompt.value.trim())
			this.prompt.value = request.display || request.prompt;
		const accepted = ready && (await this.selectOption(request.prompt, request.display));
		request.settled?.(accepted);
	};

	/** Apply or skip a sensitive action the agent proposed (create doctype, seed data,
	 * global settings). The privileged write happens server-side in the endpoint;
	 * we reload the session so the message's status flips out of "pending_action". */
	confirmPendingAction = async (message: ChatMessage, decision: "apply" | "skip", skip: string[] = []) => {
		try {
			const res = await createResource({
				url: "builder.ai.api.confirm_pending_settings",
				method: "POST",
			}).submit({ message_id: message.id, decision, skip });
			await this.loadSession();
			// a page card shows how each page came out itself
			if (decision === "apply" && !res?.pages) toast.success(res?.message || "Applied");
			this.scroll.toLatest();
			if (res?.resumed && !this.isSubmitting.value) this.beginResumedTurn();
		} catch (e: any) {
			toast.error(e?.messages?.[0] || "Could not apply the change");
		}
	};

	/** Running state for a turn the server started itself, after a confirmed action.
	 * Must run after loadSession, which would drop the placeholder. */
	beginResumedTurn = () => {
		const assistantMessage = buildLocalMessage("assistant", "", { status: "running" });
		this.messages.value.push(assistantMessage);
		this.turnCount++;
		this.clearTurnTimers();
		this.pendingAssistantId.value = assistantMessage.id;
		this.previewBlocks.value = null;
		this.summaryContent.value = "";
		this.liveSteps.value = [];
		this.dispatcher.reset();
		this.isSubmitting.value = true;
		this.armSilence();
		this.scroll.follow();
	};

	/** Ask the backend to abort the in-flight turn at its next stream chunk.
	 * Anthropic/OpenRouter stop billing once the stream is closed. The backend's
	 * cancelled `complete` event lands only after the next chunk + a round trip,
	 * so we show "Cancelling" locally right away for instant feedback; that event
	 * (or onError/onClarify) clears isCancelling when the turn actually ends. */
	/** What the user sent while a turn ran, until the loop reads it in. */
	readonly queuedNotes = ref<string[]>([]);

	/** Send the composer to the running turn, which reads it in at its next round. With
	 * `now`, the turn drops the step it is on and reads every queued note straight away. */
	steer = async (now = false) => {
		const text = this.prompt.value.trim();
		if (!this.sessionId.value || !(text || (now && this.queuedNotes.value.length))) return;
		this.prompt.value = "";
		if (text) this.queuedNotes.value.push(text);
		const res: { status?: string } | null = await createResource({ url: "builder.ai.api.steer" })
			.submit({ session_id: this.sessionId.value, prompt: text, now })
			.catch(() => null);
		// the turn ended before the note landed, so it goes out as the next turn
		if (res?.status === "not_running" && !this.isSubmitting.value) this.releaseNotes(true);
	};

	/** Pull the notes Bob hasn't read yet back into the composer, ahead of the draft. A
	 * note it already read stays in the chat: the server only hands back unread ones. */
	takeBackNotes = async () => {
		if (!this.sessionId.value) return;
		const res: { notes?: string[] } | null = await createResource({ url: "builder.ai.api.take_back_notes" })
			.submit({ session_id: this.sessionId.value })
			.catch(() => null);
		const notes = res?.notes ?? [];
		for (const note of notes) {
			const at = this.queuedNotes.value.indexOf(note);
			if (at !== -1) this.queuedNotes.value.splice(at, 1);
		}
		this.prompt.value = [...notes, this.prompt.value.trim()].filter(Boolean).join("\n\n");
	};

	/** What the user typed in this chat, newest first, for Up in the composer. */
	readonly sentPrompts = computed(() =>
		this.messages.value
			.filter((m) => m.role === "user" && !m.metadata?.displayText)
			.map((m) => m.content.trim())
			.filter((text, i, all) => text && text !== all[i - 1])
			.reverse(),
	);

	onNote = (data: { text?: string; session_id?: string }) => {
		if (this.isForeignSession(data) || !data.text) return;
		this.armSilence();
		const queued = this.queuedNotes.value.indexOf(data.text);
		if (queued !== -1) this.queuedNotes.value.splice(queued, 1);
		// before the turn's reply, where the server saved it
		const reply = this.messages.value.findIndex((m) => m.id === this.pendingAssistantId.value);
		const at = reply === -1 ? this.messages.value.length : reply;
		this.messages.value.splice(at, 0, buildLocalMessage("user", data.text));
	};

	/** Notes the turn ended without reading: sent as the next turn, or put back in the
	 * composer when the turn stopped for the user (cancel, error, a question card, or a
	 * card waiting for their OK, which only takes a click while it is the last message). */
	private releaseNotes(send: boolean) {
		if (!this.queuedNotes.value.length) return;
		const text = this.queuedNotes.value.join("\n\n");
		this.queuedNotes.value = [];
		this.prompt.value = [text, this.prompt.value.trim()].filter(Boolean).join("\n\n");
		const awaitsOk = this.messages.value.at(-1)?.metadata?.status === "pending_action";
		if (send && !awaitsOk) this.submitPrompt();
	}

	cancel = async () => {
		if (!this.sessionId.value && this.liveSend) {
			// the turn's session isn't known yet; cancel it the moment run names it
			this.cancelOnceKnown = true;
			this.progressMessage.value = "Cancelling…";
			return;
		}
		if (!this.sessionId.value || !this.isSubmitting.value || this.isCancelling.value) return;
		this.isCancelling.value = true;
		this.progressMessage.value = "Cancelling…";
		this.replacePendingAssistant("Cancelling…", { status: "running" });
		const settle = async (note?: string) => {
			if (!this.isCancelling.value) return;
			this.endCanvasBuild(!!this.previewBlocks.value);
			this.resetTransientState();
			await this.loadSession();
			if (note) toast.info(note);
		};
		const resetStuckCancel = () => settle("That run is no longer active.");
		try {
			const res: any = await createResource({ url: "builder.ai.api.cancel" }).submit({
				session_id: this.sessionId.value,
			});
			// No live job runs the turn (it crashed, was killed or timed out): nothing
			// will ever acknowledge the flag, so resolve the UI now.
			if (res?.status === "not_running") await resetStuckCancel();
			// The turn was still waiting for a worker, and now never starts.
			else if (res?.status === "queued") await settle();
		} catch {
			// Ignore — the user will see the event when it arrives.
		}
		// Watchdog: a wedged run (e.g. a stalled provider connection) can't reach its
		// next cancellation check. Don't leave "Cancelling…" up forever.
		clearTimeout(this.cancelWatchdog);
		this.cancelWatchdog = setTimeout(resetStuckCancel, 20000);
	};

	/** Send the composer's prompt. Resolves with whether the server accepted the turn. */
	submitPrompt = async (): Promise<boolean> => {
		if (!this.canSubmit.value || !this.pageId.value || this.isUnsavedPage.value) return false;
		// submitting pins the current chat over any session choice still in flight
		this.sessionIntentEpoch++;
		const pageId = this.pageId.value;
		const sessionId = this.sessionId.value;
		const turn = ++this.turnCount;
		this.liveSend = turn;
		this.clearTurnTimers();
		// a page or chat switch resets liveSend, and this send must then stand down
		const stillOwned = () => this.pageId.value === pageId && this.liveSend === turn;

		const userText = this.prompt.value.trim();
		this.prompt.value = "";

		// Only explicitly attached blocks travel with the message.
		const selectedBlockContext = this.attachedBlocks.value.map((b) => ({ id: b.id, label: b.label }));
		const selectedIds = this.attachedBlocks.value.map((b) => b.id);
		this.attachedBlocks.value = [];
		const { images, documents } = this.attachments.take();

		const displayText = this.pendingDisplayText;
		this.pendingDisplayText = null;

		const contextMeta: Record<string, any> = {};
		if (selectedBlockContext.length) contextMeta.selectedBlockContext = selectedBlockContext;
		if (images.length) contextMeta.attachedImages = sentImages(images);
		if (documents.length) contextMeta.attachedDocuments = sentDocuments(documents);
		if (displayText) contextMeta.displayText = displayText;

		const userMessage = buildLocalMessage("user", userText, contextMeta);
		// Empty on purpose: the panel shows a "Thinking" shimmer for a running turn
		// with no timeline yet, and the first step replaces it a moment later.
		const assistantMessage = buildLocalMessage("assistant", "", { status: "running" });
		this.messages.value.push(userMessage, assistantMessage);
		this.pendingAssistantId.value = assistantMessage.id;
		this.scroll.toLatest();
		this.previewBlocks.value = null;
		this.summaryContent.value = "";
		this.liveSteps.value = [];
		this.dispatcher.reset();
		this.isSubmitting.value = true;
		this.armSilence();

		try {
			// The server edits the page authoritatively from draft_blocks — flush any
			// unsaved canvas changes first so the turn (and its revert snapshot) starts
			// from exactly what the user sees.
			await this.pageStore.savePage();
			if (!stillOwned()) return false;
			const result = await createResource({
				url: "builder.ai.api.run",
				makeParams: () => ({
					prompt: userText,
					page_id: pageId,
					model: this.selectedModel.value,
					session_id: sessionId,
					...(selectedIds.length ? { selected_block_ids: selectedIds } : {}),
					...(selectedBlockContext.length ? { selected_block_context: selectedBlockContext } : {}),
					...(images.length ? { images } : {}),
					...(documents.length ? { documents } : {}),
					...(displayText ? { display_text: displayText } : {}),
					canvas_theme: this.builderStore.canvasDarkMode ? "dark" : "light",
					...(this.selectedEffort.value ? { effort: this.selectedEffort.value } : {}),
				}),
			}).submit();
			if (!stillOwned()) return true;
			const response = result as { session_id?: string; status?: string; message?: string };
			if (response.session_id) this.sessionId.value = response.session_id;
			// a blank chat's first send created its session; list it in the switcher
			if (!sessionId) this.loadSessions();
			return true;
		} catch (error) {
			if (stillOwned()) this.failSend([userMessage.id, assistantMessage.id], displayText || userText, error);
			return false;
		} finally {
			if (this.liveSend === turn) {
				this.liveSend = 0;
				this.replayHeldEvents();
			}
		}
	};

	/** The send failed before any turn started, so nothing reached the chat: take
	 * the optimistic bubbles back out and hand the prompt back to the composer, as the
	 * user wrote it (a requested turn's words, not what was added to them for Bob). */
	private failSend(messageIds: string[], userText: string, error: unknown) {
		this.messages.value = this.messages.value.filter((m) => !messageIds.includes(m.id));
		this.pendingAssistantId.value = null;
		this.isSubmitting.value = false;
		if (!this.prompt.value.trim()) this.prompt.value = userText;
		toast.error(getErrorMessage(error, "Could not send the message"));
	}

	/** Revert an AI turn in ONE go: restore the page to the snapshot taken just before it
	 * — blocks, page data AND client scripts (created ones get unlinked, edited ones
	 * reverted) — and rewind the conversation, removing this message and everything after.
	 * The pre-turn snapshot is the single source of truth; there is no separate undo. */
	revertTurn = async (message: ChatMessage) => {
		const snapshot: string | undefined = message.metadata?.revertSnapshot;
		// a running turn is still writing the draft the snapshot would replace, and
		// restoring reloads the page onto the active canvas, a component's while one is open
		if (!snapshot || !this.sessionId.value || this.isSubmitting.value || !this.isEditingPage.value) return;
		const confirmed = await confirm(
			"Revert this AI edit? The page (blocks and scripts) returns to how it was just before this turn, and this message and everything after it are removed from the chat. Blocks reach your live page when you publish, scripts at once. If this edit was already published, only the draft goes back.",
		);
		if (!confirmed) return;
		// 1. Rewind the conversation server-side (delete this turn + everything after).
		await createResource({ url: "builder.ai.api.revert_to_message" })
			.submit({ session_id: this.sessionId.value, message_id: message.id })
			.catch(() => null);
		// 2. Restore the page draft + scripts from the pre-turn snapshot. restore_snapshot
		// re-applies blocks, page data and the client-script set/content, then re-fetches
		// the page (which refreshes activePageScripts), so scripts revert in the same step.
		await this.pageStore.restoreSnapshot(snapshot);
		// 3. Reload the (now truncated) chat — restoreSnapshot doesn't touch the session.
		await this.loadSession();
		this.scroll.toLatest();
	};

	selectBlockById = (blockId: string) => {
		const block = this.pageCanvas.value?.findBlock(blockId);
		if (!block) return;
		this.canvasStore.selectBlock(block, null, true, true);
	};

	openScriptByName = (scriptName: string) => {
		this.builderStore.openClientScript = scriptName;
	};

	/** Refetch the picker's models. Called on mount and again whenever Settings
	 * closes: connecting a provider or enabling a model happens over there, and
	 * without this the picker keeps whatever list it was given at mount. */
	loadModels() {
		createResource({
			url: "builder.ai.api.get_ai_models",
			auto: true,
			onSuccess: (data: AIProvider[]) => {
				this.availableModels.value = data;
			},
		});
	}

	async mount() {
		if (this.pageId.value)
			attachAIChatListeners(this.builderStore.realtime, this.pageId.value, this.handlers);
		this.builderStore.realtime.onConnect(this.onSocketConnect);
		document.addEventListener("visibilitychange", this.onVisibilityChange);
		if (this.builderStore.isAIEnabled) this.loadModels();
		await this.loadSession();
	}

	unmount() {
		if (this.pageId.value)
			detachAIChatListeners(this.builderStore.realtime, this.pageId.value, this.handlers);
		this.builderStore.realtime.offConnect(this.onSocketConnect);
		document.removeEventListener("visibilitychange", this.onVisibilityChange);
		this.stopTurnChecks();
	}
}
