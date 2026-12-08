import type Block from "@/block";
import { __ } from "@/translation";
import { SearchDocument, type DocumentOptions } from "@/utils/search";

export type SourceKind = "live" | "page" | "component";

export interface RemotePage {
	name: string;
	title: string;
	route?: string;
	modified?: string;
	read_only?: boolean;
	root: BlockOptions;
}

export interface RemoteComponent {
	name: string;
	title: string;
	modified?: string;
	root: BlockOptions;
}

const TEXT_TAGS = /^(p|span|h[1-6]|label|li|blockquote)$/;

function elementIcon(element: string) {
	if (element === "img") return "lucide-image";
	if (element === "a") return "lucide-link";
	if (element === "video") return "lucide-film";
	return TEXT_TAGS.test(element) ? "lucide-type" : "lucide-square";
}

function indexBlocks(block: Block, blocks = new Map<string, Block>()) {
	blocks.set(block.blockId, block);
	block.children?.forEach((child) => indexBlocks(child, blocks));
	return blocks;
}

// one searched tree: the open canvas, another page from the server, or a component definition
export class SearchSource {
	constructor(
		readonly document: SearchDocument,
		readonly kind: SourceKind,
		readonly name: string,
		readonly route?: string,
		private blocks?: Map<string, Block>,
	) {}

	static live(root: Block, name: string, options: DocumentOptions) {
		const document = SearchDocument.fromBlock(root, options);
		return new SearchSource(document, "live", name, undefined, indexBlocks(root));
	}

	// a page may share a component's name, and occurrence keys start with the document id
	static componentId(name: string) {
		return `component:${name}`;
	}

	static page(page: RemotePage) {
		const readOnlyReason = page.read_only ? __("Protected pages can't be changed here") : undefined;
		const document = SearchDocument.fromJSON(page.root, { id: page.name, title: page.title, readOnlyReason });
		return new SearchSource(document, "page", page.name, page.route);
	}

	static component(component: RemoteComponent) {
		const document = SearchDocument.fromJSON(component.root, {
			id: SearchSource.componentId(component.name),
			title: component.title,
			readOnlyReason: __("Open the component to replace inside it"),
		});
		return new SearchSource(document, "component", component.name);
	}

	get isLive() {
		return this.kind === "live";
	}

	get title() {
		return this.document.title || this.name;
	}

	findBlock(blockId: string) {
		return this.blocks?.get(blockId) ?? null;
	}

	blockIcon(blockId: string) {
		const block = this.findBlock(blockId);
		if (block) return block.getIcon();
		return elementIcon(this.document.block(blockId)?.element().value.toLowerCase() ?? "");
	}
}
