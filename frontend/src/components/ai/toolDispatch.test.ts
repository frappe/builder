import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";

vi.mock("@/utils/helpers", () => ({ getBlockInstance: (options: BlockOptions) => fakeBlock(options) }));

import { ToolDispatcher } from "./toolDispatch";

type FakeBlock = { blockId: string; children: FakeBlock[]; addChild: (child: FakeBlock) => void };

function fakeBlock(options: BlockOptions): FakeBlock {
	const block: FakeBlock = {
		blockId: options.blockId as string,
		children: [],
		addChild: (child) => block.children.push(child),
	};
	return block;
}

describe("applying Bob's canvas ops", () => {
	it("adds a block once, even when its op lands on a draft that already holds it", () => {
		const root = fakeBlock({ blockId: "root" } as BlockOptions);
		const canvas = ref({ getRootBlock: () => root }) as any;
		const dispatcher = new ToolDispatcher({} as any, canvas);
		const op = { parent_block_id: "root", block_json: { blockId: "hero", element: "section" } };

		dispatcher.applyToolOperation("add_block", op);
		dispatcher.applyToolOperation("add_block", op);

		expect(root.children.map((child) => child.blockId)).toEqual(["hero"]);
	});
});
