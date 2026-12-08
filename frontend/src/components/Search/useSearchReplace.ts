import type BuilderCanvas from "@/components/BuilderCanvas.vue";
import useCanvasStore from "@/stores/canvasStore";
import { __ } from "@/translation";
import { getErrorMessage } from "@/utils/helpers";
import { buildOps, invertOp, type FieldOp, type ReplacementInput, type ReplacePlan } from "@/utils/search";
import { call, toast } from "frappe-ui";
import { ref, toRaw, unref } from "vue";
import { applyLiveOps } from "./applyLiveOps";
import type { SearchedSource } from "./searchGroups";

type Canvas = InstanceType<typeof BuilderCanvas>;

interface PageOutcome {
	status: string;
	applied: number;
	conflicts: number;
	// indexes of the ops that landed
	applied_ops: number[];
}

const UNDO_TOAST_DURATION = 10000;
// each replace's toast takes the last one's place, so stepping through matches doesn't stack them
const TOAST_ID = "search-replace";

// a count's note in its singular or plural wording; nothing for none
function countNote(count: number, one: string, many: string) {
	if (!count) return "";
	return count === 1 ? one : many;
}

const latestEntry = (canvas: Canvas) => toRaw(unref(canvas.history?.undoStack)?.[0]) ?? null;
const currentEntry = (canvas: Canvas) => toRaw(canvas.history?.current()) ?? null;

// one history step on the open canvas, undone only while it's still the latest edit
class LiveReplace {
	applied: FieldOp[] = [];
	conflicts: FieldOp[] = [];
	// the history records on either side of the step
	private before: unknown = null;
	private after: unknown = null;

	constructor(
		private canvas: Canvas,
		private plan: ReplacePlan,
		private documentId: string,
	) {}

	async run() {
		const findBlock = (blockId: string) => this.canvas.findBlock(blockId);
		const result = await applyLiveOps(this.canvas.history, findBlock, this.plan.ops);
		this.applied = result.applied;
		this.conflicts = result.conflicts;
		if (this.applied.length) {
			this.before = latestEntry(this.canvas);
			this.after = currentEntry(this.canvas);
		}
		return this;
	}

	get replaced() {
		return this.plan.count(this.applied);
	}

	get skipped() {
		return this.plan.count(this.conflicts);
	}

	get moves() {
		return this.plan.moves(this.applied);
	}

	get appliedOps() {
		return new Map([[this.documentId, this.applied]]);
	}

	get blockCount() {
		return new Set(this.applied.map((op) => op.blockId)).size;
	}

	// after Mod+Z and a new edit, the record before the step is the latest again, so the one after must match too
	undo() {
		if (
			!this.before ||
			latestEntry(this.canvas) !== this.before ||
			currentEntry(this.canvas) !== this.after
		) {
			return false;
		}
		this.canvas.history?.undo();
		return true;
	}
}

// drafts written on the server, each page snapshotted first
class PagesReplace {
	private outcomes: Record<string, PageOutcome> = {};

	constructor(private plans: Map<string, ReplacePlan>) {}

	async run() {
		const changes = Object.fromEntries([...this.plans].map(([page, plan]) => [page, plan.ops]));
		this.outcomes = await call<Record<string, PageOutcome>>("builder.search.replace_in_pages", { changes });
		return this;
	}

	get changedPages() {
		return Object.keys(this.outcomes).filter((page) => this.outcomes[page].applied > 0);
	}

	get replaced() {
		return this.sum((page, plan) => plan.count(this.appliedOps(page)));
	}

	// matches on pages that took the replace, whose value changed since the search
	get skipped() {
		return this.sum((page, plan) => {
			const applied = new Set(this.appliedOps(page));
			return this.wasTried(page) ? plan.count(plan.ops.filter((op) => !applied.has(op))) : 0;
		});
	}

	get moves() {
		return new Map([...this.plans].flatMap(([page, plan]) => [...plan.moves(this.appliedOps(page))]));
	}

	// by page name, which is the page's document id
	get appliedOpsByPage() {
		return new Map(this.changedPages.map((page) => [page, this.appliedOps(page)]));
	}

	get failed() {
		return this.countStatus((status) => status === "failed");
	}

	// busy, protected, deleted, or not the user's to edit
	get unavailable() {
		return this.countStatus((status) => status !== "failed" && !this.isTried(status));
	}

	// the ops that landed, turned around: a value edited since the replace stays as it is
	async undo() {
		const changes = Object.fromEntries(
			this.changedPages.map((page) => [page, this.appliedOps(page).map(invertOp)]),
		);
		const outcomes = Object.values(
			await call<Record<string, PageOutcome>>("builder.search.undo_replace", { changes }),
		);
		return {
			restored: outcomes.filter((outcome) => outcome.applied > 0).length,
			kept: outcomes.reduce((total, outcome) => total + (outcome.conflicts || 0), 0),
		};
	}

	private appliedOps(page: string) {
		const ops = this.plans.get(page)?.ops ?? [];
		return (this.outcomes[page]?.applied_ops ?? []).map((index) => ops[index]).filter(Boolean);
	}

	private isTried(status: string) {
		return status === "changed" || status === "unchanged";
	}

	private wasTried(page: string) {
		return this.isTried(this.outcomes[page]?.status ?? "");
	}

	private sum(count: (page: string, plan: ReplacePlan) => number) {
		return [...this.plans].reduce((total, [page, plan]) => total + count(page, plan), 0);
	}

	private countStatus(matches: (status: string) => boolean) {
		return Object.values(this.outcomes).filter((outcome) => matches(outcome.status)).length;
	}
}

class ReplaceReport {
	private undoCallbacks: (() => void)[] = [];

	constructor(
		private live: LiveReplace | null,
		private pages: PagesReplace | null,
		private afterPagesChanged: () => void,
		private pagesError: string | null = null,
	) {}

	get replaced() {
		return (this.live?.replaced ?? 0) + (this.pages?.replaced ?? 0);
	}

	get changedCanvas() {
		return Boolean(this.live?.replaced);
	}

	// where the matches left alone moved to, by their old key
	get moves() {
		return new Map([...(this.live?.moves ?? []), ...(this.pages?.moves ?? [])]);
	}

	// the ops that landed, by document id
	get appliedOps() {
		return new Map([...(this.live?.appliedOps ?? []), ...(this.pages?.appliedOpsByPage ?? [])]);
	}

	onUndo(callback: () => void) {
		this.undoCallbacks.push(callback);
	}

	show() {
		const description = this.notes().join(" ") || undefined;
		if (!this.replaced) return toast.error(__("No replacements made"), { id: TOAST_ID, description });
		toast.success(this.message(), {
			id: TOAST_ID,
			description,
			duration: UNDO_TOAST_DURATION,
			action: { label: __("Undo"), onClick: () => this.undo() },
		});
	}

	private message() {
		const pageCount = (this.pages?.changedPages.length ?? 0) + (this.live?.replaced ? 1 : 0);
		if (this.pages?.changedPages.length) {
			if (pageCount > 1)
				return __("Replaced {0} matches on {1} pages — saved as drafts", [this.replaced, pageCount]);
			if (this.replaced === 1) return __("Replaced 1 match on 1 page — saved as a draft");
			return __("Replaced {0} matches on 1 page — saved as a draft", [this.replaced]);
		}
		const blockCount = this.live?.blockCount ?? 0;
		if (this.replaced === 1) return __("Replaced 1 match");
		if (blockCount === 1) return __("Replaced {0} matches in 1 block", [this.replaced]);
		return __("Replaced {0} matches in {1} blocks", [this.replaced, blockCount]);
	}

	private notes() {
		const skipped = (this.live?.skipped ?? 0) + (this.pages?.skipped ?? 0);
		const failed = this.pages?.failed ?? 0;
		const unavailable = this.pages?.unavailable ?? 0;
		return [
			countNote(
				skipped,
				__("1 match changed since you searched and was skipped."),
				__("{0} matches changed since you searched and were skipped.", [skipped]),
			),
			countNote(
				failed,
				__("1 page couldn't be changed (see Error Log)."),
				__("{0} pages couldn't be changed (see Error Log).", [failed]),
			),
			countNote(
				unavailable,
				__("1 page was skipped because it's busy, protected, deleted or you can't edit it."),
				__("{0} pages were skipped because they're busy, protected, deleted or you can't edit them.", [
					unavailable,
				]),
			),
			this.pagesError ? __("Couldn't replace on other pages: {0}", [this.pagesError]) : "",
		].filter(Boolean);
	}

	private async undo() {
		const liveUndone = this.live?.undo() ?? false;
		if (this.live && !liveUndone) {
			toast.warning(__("This page has changed since the replace, so it wasn't undone here"));
		}
		if (this.pages?.changedPages.length) await this.undoPages(liveUndone);
		if (!this.live || liveUndone) this.undoCallbacks.forEach((callback) => callback());
	}

	private async undoPages(liveUndone: boolean) {
		try {
			const { restored, kept } = await this.pages!.undo();
			const pages = restored + (liveUndone ? 1 : 0);
			const message =
				pages === 1 ? __("Undid the replace on 1 page") : __("Undid the replace on {0} pages", [pages]);
			const description = countNote(
				kept,
				__("1 value was edited since the replace and was kept."),
				__("{0} values were edited since the replace and were kept.", [kept]),
			);
			toast.success(message, { description: description || undefined });
		} catch (error) {
			toast.error(__("Couldn't undo the replace on other pages"), { description: getErrorMessage(error) });
		}
		this.afterPagesChanged();
	}
}

function pagePlans(targets: SearchedSource[], replacement: ReplacementInput, excluded: ReadonlySet<string>) {
	const plans = new Map<string, ReplacePlan>();
	for (const { source, results } of targets) {
		const plan = buildOps(results, replacement, excluded);
		if (plan.ops.length) plans.set(source.name, plan);
	}
	return plans;
}

/** Replaces on the open canvas and on other pages, reporting both in one toast with Undo. */
export function useSearchReplace(afterPagesChanged: () => void) {
	const canvasStore = useCanvasStore();
	const replacing = ref(false);

	function replaceLive(
		target: SearchedSource | undefined,
		replacement: ReplacementInput,
		excluded: ReadonlySet<string>,
	) {
		const canvas = canvasStore.activeCanvas;
		if (!canvas || !target) return null;
		const plan = buildOps(target.results, replacement, excluded);
		if (!plan.ops.length) return null;
		return new LiveReplace(canvas, plan, target.results.document.id).run();
	}

	async function replacePages(
		targets: SearchedSource[],
		replacement: ReplacementInput,
		excluded: ReadonlySet<string>,
	) {
		const plans = pagePlans(targets, replacement, excluded);
		return plans.size ? new PagesReplace(plans).run() : null;
	}

	// the report of what changed, or null when the replace failed or another is still running
	async function replace(
		targets: SearchedSource[],
		replacement: ReplacementInput,
		excluded: ReadonlySet<string>,
	) {
		if (replacing.value) return null;
		replacing.value = true;
		try {
			const live = await replaceLive(
				targets.find(({ source }) => source.isLive),
				replacement,
				excluded,
			);
			let pagesError: string | null = null;
			const pages = await replacePages(
				targets.filter(({ source }) => source.kind === "page"),
				replacement,
				excluded,
			).catch((error) => {
				// with nothing changed on the canvas either, the whole replace failed
				if (!live?.replaced) throw error;
				pagesError = getErrorMessage(error);
				return null;
			});
			const report = new ReplaceReport(live, pages, afterPagesChanged, pagesError);
			report.show();
			// after a failure the other pages may or may not have changed, so they're searched again too
			if (pages || pagesError) afterPagesChanged();
			return report;
		} catch (error) {
			toast.error(__("Replace failed"), { id: TOAST_ID, description: getErrorMessage(error) });
			return null;
		} finally {
			replacing.value = false;
		}
	}

	return { replace, replacing };
}
