import { applyOpsToBlocks, type ApplyResult, type FieldOp } from "@/utils/search";
import type { useCanvasHistory } from "@/utils/useCanvasHistory";
import { nextTick } from "vue";

type History = Pick<ReturnType<typeof useCanvasHistory>, "pause" | "resume">;
type FindBlock = Parameters<typeof applyOpsToBlocks>[0];

/** Applies ops to a live canvas as one undo step, resolving once history has recorded it. */
export async function applyLiveOps(
	history: History | null | undefined,
	findBlock: FindBlock,
	ops: FieldOp[],
) {
	const pauseId = history?.pause();
	let result: ApplyResult = { applied: [], conflicts: [] };
	try {
		result = applyOpsToBlocks(findBlock, ops);
	} finally {
		// deep watchers that record history fire after the writes return
		await nextTick();
		if (pauseId) history?.resume(pauseId, result.applied.length > 0, true);
	}
	return result;
}
