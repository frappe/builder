const CACHE_SIZE = 2000;
const cache = new Map<string, string[]>();
const reorders = new Map<string, boolean>();

// unlike DOMParser, a template keeps a leading <script>/<style> in place, and nothing in it runs
function parse(html: string) {
	const template = document.createElement("template");
	template.innerHTML = html;
	return template;
}

const HIDDEN_ELEMENTS = new Set(["script", "style"]);

// rejecting script and style skips their whole subtree, inline SVG's <style> included
const skipHidden = (node: Node) =>
	HIDDEN_ELEMENTS.has((node as Element).localName) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;

function visibleTextNodes(template: HTMLTemplateElement) {
	const show = NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT;
	const walker = document.createTreeWalker(template.content, show, { acceptNode: skipHidden });
	const nodes: Text[] = [];
	while (walker.nextNode()) {
		if (walker.currentNode.nodeType === Node.TEXT_NODE) nodes.push(walker.currentNode as Text);
	}
	return nodes;
}

function remember<T>(store: Map<string, T>, html: string, value: T) {
	if (store.size >= CACHE_SIZE) store.delete(store.keys().next().value as string);
	store.set(html, value);
	return value;
}

// the text of every visible text node, in document order; the index is what rewriteTextNodes targets
export function textNodes(html: string): string[] {
	// without markup, entities or characters the parser rewrites, the whole string is one text node
	if (!/[<&\r\0]/.test(html)) return html ? [html] : [];
	return (
		cache.get(html) ??
		remember(
			cache,
			html,
			visibleTextNodes(parse(html)).map((node) => node.data),
		)
	);
}

export function rewriteTextNodes(html: string, texts: Map<number, string>) {
	const template = parse(html);
	visibleTextNodes(template).forEach((node, index) => {
		if (texts.has(index)) node.data = texts.get(index)!;
	});
	return template.innerHTML;
}

const TEMPLATE_TAG = /\{[{%#]/;
const MARKUP = /<!--[\s\S]*?-->|<[^>]*>/g;

const squashedText = (html: string) => (parse(html).content.textContent || "").replace(/\s+/g, "");

/**
 * Whether parsing moves text, as it does to a Jinja loop between <table> and <tr>: the text is
 * hoisted out of the table. Rewriting such HTML from its parsed form would break the template,
 * so its text can be searched but not replaced. Only HTML with template tags is checked.
 */
export function reordersText(html: string) {
	if (!TEMPLATE_TAG.test(html)) return false;
	return (
		reorders.get(html) ??
		remember(reorders, html, squashedText(html) !== squashedText(html.replace(MARKUP, "")))
	);
}
