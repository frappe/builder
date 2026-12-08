export type FieldKind = "text" | "name" | "tag" | "style" | "attribute" | "class" | "data";

export interface SearchOptions {
	matchCase: boolean;
	wholeWord: boolean;
	regex: boolean;
	preserveCase: boolean;
	// kinds whose matches must be the whole value, as an overview item counts them; no toggle in the UI
	wholeValue: FieldKind[];
	// matches in a style value must be a whole url() argument, as an overview image counts them
	wholeUrl: boolean;
}

export const defaultSearchOptions: SearchOptions = {
	matchCase: false,
	wholeWord: false,
	regex: false,
	preserveCase: true,
	wholeValue: [],
	wholeUrl: false,
};

// a picked design token: searches for, or inserts, var(--<token doc name>)
export type TokenRef = { token: string };
export type QueryInput = string | TokenRef;
export type ReplacementInput = string | TokenRef;

export interface TextRange {
	start: number;
	end: number;
}

// the characters a CSS value token ends at, and the tokens between them
const STYLE_SEPARATOR = /[\s,()/"']/;
const STYLE_TOKENS = /[^\s,()/"']+/g;
const isStyleTokenChar = (char: string) => !STYLE_SEPARATOR.test(char);
const isIdentifierChar = (char: string) => /[\w$]/.test(char);
const isWordChar = (char: string) => /\w/.test(char) || char.toLowerCase() !== char.toUpperCase();

// matching inside these must not cut a CSS value token or a data path segment in half
const KIND_TOKEN_CHAR: Partial<Record<FieldKind, (char: string) => boolean>> = {
	style: isStyleTokenChar,
	data: isIdentifierChar,
};
const WHOLE_VALUE_KINDS = new Set<FieldKind>(["class", "tag"]);
const CASE_PRESERVING_KINDS = new Set<FieldKind>(["text", "name"]);

// a value's CSS tokens, upper-cased: characters a case-insensitive match pairs up upper-case alike
export const cssTokens = (value: string) => value.toUpperCase().match(STYLE_TOKENS) ?? [];

// an edge that is itself a separator (",", "(", " "…) needs no separator beside it
function hasBoundaries(value: string, { start, end }: TextRange, isTokenChar: (char: string) => boolean) {
	const startsClean = !isTokenChar(value[start]) || start === 0 || !isTokenChar(value[start - 1]);
	const endsClean = !isTokenChar(value[end - 1]) || end === value.length || !isTokenChar(value[end]);
	return startsClean && endsClean;
}

const URL_OPENING = /(?<![\w-])url\(\s*/gi;

// where the first `char` from `from` that no backslash escapes is, or -1
function unescaped(value: string, from: number, char: string) {
	for (let index = from; index < value.length; index++) {
		if (value[index] === "\\") index++;
		else if (value[index] === char) return index;
	}
	return -1;
}

// a quoted argument runs to its closing quote, an unquoted one to the ")" (without the spaces before it)
function urlArgument(value: string, from: number): TextRange | null {
	const quote = value[from];
	if (quote !== '"' && quote !== "'") {
		const close = unescaped(value, from, ")");
		if (close === -1) return null;
		const end = from + value.slice(from, close).trimEnd().length;
		return end > from ? { start: from, end } : null;
	}
	const end = unescaped(value, from + 1, quote);
	const closed = end > from + 1 && /^\s*\)/.test(value.slice(end + 1));
	return closed ? { start: from + 1, end } : null;
}

// the argument of each url() in a style value, as written (escapes kept): Builder writes url("…") whatever
// the URL holds, spaces and parentheses included
export function cssUrls(value: string): TextRange[] {
	const ranges: TextRange[] = [];
	URL_OPENING.lastIndex = 0;
	while (URL_OPENING.exec(value)) {
		const range = urlArgument(value, URL_OPENING.lastIndex);
		if (!range) continue;
		ranges.push(range);
		// a url( inside a quoted URL is part of it
		URL_OPENING.lastIndex = range.end;
	}
	return ranges;
}

const isWholeUrl = (value: string, { start, end }: TextRange) =>
	cssUrls(value).some((url) => url.start === start && url.end === end);

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// a space typed in the query also finds the no-break space &nbsp; decodes to
const plainPattern = (text: string) => escapeRegExp(text).replace(/ /g, "[ \\u00a0]");

interface Matcher {
	// the first match starting at or after `from`
	next(value: string, from: number): TextRange | null;
}

class RegexMatcher implements Matcher {
	constructor(readonly pattern: RegExp) {}

	next(value: string, from: number) {
		this.pattern.lastIndex = from;
		const match = this.pattern.exec(value);
		return match && { start: match.index, end: match.index + match[0].length };
	}
}

const SPACE = 32;
const NO_BREAK_SPACE = 160;
const isAscii = (text: string) => /^[\x00-\x7f]*$/.test(text);

// plain text found without a regex: compiling one costs more than searching a short value, and an
// overview counts each of its items with a query of its own. It finds what plainPattern's regex finds;
// a case-insensitive one only for ASCII text, which only ASCII letters fold onto.
class LiteralMatcher implements Matcher {
	private text: string;

	constructor(
		text: string,
		private matchCase: boolean,
	) {
		this.text = matchCase ? text : text.toLowerCase();
	}

	static fits(text: string, matchCase: boolean) {
		return matchCase || isAscii(text);
	}

	next(value: string, from: number) {
		const length = this.text.length;
		for (let start = from; start <= value.length - length; start++) {
			if (this.matchesAt(value, start)) return { start, end: start + length };
		}
		return null;
	}

	private matchesAt(value: string, start: number) {
		for (let index = 0; index < this.text.length; index++) {
			if (!this.same(value.charCodeAt(start + index), this.text.charCodeAt(index))) return false;
		}
		return true;
	}

	private same(char: number, wanted: number) {
		if (char === wanted) return true;
		if (wanted === SPACE) return char === NO_BREAK_SPACE;
		return !this.matchCase && char >= 65 && char <= 90 && char + 32 === wanted;
	}
}

// a (…) group whose contents nest up to `depth` more levels
const parenthesised = (depth: number): string =>
	depth ? `\\((?:[^()]|${parenthesised(depth - 1)})*\\)` : "\\([^()]*\\)";

// var(--id) and var(--id, fallback), where the fallback may itself hold var() or rgb()
const tokenPattern = (name: string) =>
	`var\\(\\s*--${escapeRegExp(name)}\\s*(?:,(?:[^()]|${parenthesised(2)})*)?\\)`;

// a pattern of only anchors and lookarounds (^, $, \b, (?=…)) matches empty text: the place it inserts at
const ZERO_WIDTH = /^(?:\^|\$|\\[bB]|\(\?<?[=!](?:[^()\\]|\\.)*\))+$/;

// the browser's message repeats the pattern and its flags before the reason
const regexError = (error: unknown) =>
	(error as Error).message.replace(/^Invalid regular expression: \/[\s\S]*\/\w*: /, "");

const countCased = (text: string) =>
	[...text].filter((char) => char.toLowerCase() !== char.toUpperCase()).length;

const capitalise = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

// a single capital ("I") reads as capitalised, not all caps
function matchCaseOf(matched: string, replacement: string) {
	const cased = countCased(matched);
	if (!cased) return replacement;
	if (matched === matched.toLowerCase()) return replacement.toLowerCase();
	if (cased > 1 && matched === matched.toUpperCase()) return replacement.toUpperCase();
	return matched[0] === matched[0].toLowerCase() ? replacement : capitalise(replacement);
}

export class SearchQuery {
	readonly options: SearchOptions;
	readonly error: string | null = null;
	private readonly matcher: Matcher | null = null;
	private readonly wholeValueKinds: Set<FieldKind>;
	// empty matches are kept only for a pattern made to insert (^, $, \b); a* would insert everywhere
	private readonly insertsAtEmpty: boolean;
	private stickyPattern: RegExp | null = null;

	constructor(
		readonly input: QueryInput,
		options: Partial<SearchOptions> = {},
	) {
		this.options = { ...defaultSearchOptions, ...options };
		this.wholeValueKinds = new Set(this.options.wholeValue);
		this.insertsAtEmpty = this.options.regex && typeof input === "string" && ZERO_WIDTH.test(input);
		try {
			this.matcher = this.compile();
		} catch (error) {
			this.error = regexError(error);
		}
	}

	get isToken() {
		return typeof this.input !== "string";
	}

	get isEmpty() {
		return !this.matcher;
	}

	appliesTo(kind: FieldKind) {
		return !this.isEmpty && (!this.isToken || kind === "style");
	}

	findAll(value: string, kind: FieldKind): TextRange[] {
		if (!this.matcher || !this.appliesTo(kind)) return [];
		const ranges: TextRange[] = [];
		let from = 0;
		for (let range = this.matcher.next(value, from); range; range = this.matcher.next(value, from)) {
			const empty = range.start === range.end;
			// an empty match would be found at the same place forever
			from = empty ? range.end + 1 : range.end;
			if (empty && !this.insertsAtEmpty) continue;
			if (this.accepts(value, range, kind)) ranges.push(range);
			else from = range.start + 1;
		}
		return ranges;
	}

	// CSS tokens (as cssTokens gives them) that every value this query matches in a field of the kind
	// holds: each run between separators of a style, class or tag match, or of a whole-value match, is a
	// whole token of the value. None when a match may cut a token, as in text or with a regex.
	requiredTokens(kind: FieldKind): string[] {
		if (!this.matcher || (this.options.regex && !this.isToken)) return [];
		const literal = typeof this.input === "string" ? this.input : `--${this.input.token}`;
		const bounded = kind === "style" || WHOLE_VALUE_KINDS.has(kind) || this.wholeValueKinds.has(kind);
		return bounded ? cssTokens(literal) : [];
	}

	// a token reference only fits in a style value
	replaces(kind: FieldKind, replacement: ReplacementInput) {
		return typeof replacement === "string" || kind === "style";
	}

	// the text that replaces one occurrence, or null when this replacement doesn't apply to the kind
	replacementText(value: string, kind: FieldKind, range: TextRange, replacement: ReplacementInput) {
		if (!this.replaces(kind, replacement)) return null;
		if (typeof replacement !== "string") return `var(--${replacement.token})`;
		if (this.options.regex && !this.isToken) return this.expand(value, range, replacement);
		const matched = value.slice(range.start, range.end);
		const preserve = this.options.preserveCase && !this.isToken && CASE_PRESERVING_KINDS.has(kind);
		return preserve ? matchCaseOf(matched, replacement) : replacement;
	}

	private compile(): Matcher | null {
		const { input, options } = this;
		if (typeof input !== "string") return new RegexMatcher(new RegExp(tokenPattern(input.token), "g"));
		if (!input) return null;
		if (!options.regex && LiteralMatcher.fits(input, options.matchCase)) {
			return new LiteralMatcher(input, options.matchCase);
		}
		const flags = options.matchCase ? "g" : "gi";
		return new RegexMatcher(new RegExp(options.regex ? input : plainPattern(input), flags));
	}

	private accepts(value: string, range: TextRange, kind: FieldKind) {
		if (this.isToken) return true;
		if (this.options.wholeUrl && kind === "style" && !isWholeUrl(value, range)) return false;
		if (this.wholeValueKinds.has(kind)) return range.start === 0 && range.end === value.length;
		if (this.options.wholeWord && !hasBoundaries(value, range, isWordChar)) return false;
		if (this.options.regex) return true;
		if (WHOLE_VALUE_KINDS.has(kind)) return range.start === 0 && range.end === value.length;
		const isTokenChar = KIND_TOKEN_CHAR[kind];
		return !isTokenChar || hasBoundaries(value, range, isTokenChar);
	}

	// String.replace with a sticky regex expands $1, $<name>, $& and $` for just this occurrence
	private expand(value: string, { start, end }: TextRange, template: string) {
		const { pattern } = this.matcher as RegexMatcher;
		this.stickyPattern ??= new RegExp(pattern.source, pattern.flags.replace("g", "") + "y");
		this.stickyPattern.lastIndex = start;
		const replaced = value.replace(this.stickyPattern, template);
		return replaced.slice(start, replaced.length - (value.length - end));
	}
}

export function snippet(value: string, { start, end }: TextRange, context = 24) {
	const collapse = (text: string) => text.replace(/\s+/g, " ");
	const from = Math.max(0, start - context);
	const to = Math.min(value.length, end + context);
	return {
		before: (from ? "…" : "") + collapse(value.slice(from, start)).trimStart(),
		hit: collapse(value.slice(start, end)),
		after: collapse(value.slice(end, to)).trimEnd() + (to < value.length ? "…" : ""),
	};
}
