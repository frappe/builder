import { describe, expect, it } from "vitest";
import {
	cssTokens,
	cssUrls,
	SearchQuery,
	snippet,
	type FieldKind,
	type QueryInput,
	type SearchOptions,
} from "./query";

const find = (input: QueryInput, value: string, kind: FieldKind, options: Partial<SearchOptions> = {}) =>
	new SearchQuery(input, options).findAll(value, kind).map(({ start, end }) => value.slice(start, end));

const replaceAll = (query: SearchQuery, value: string, kind: FieldKind, replacement: string) =>
	query
		.findAll(value, kind)
		.reverse()
		.reduce(
			(result, range) =>
				result.slice(0, range.start) +
				query.replacementText(value, kind, range, replacement) +
				result.slice(range.end),
			value,
		);

describe("plain matching", () => {
	it("ignores case unless match case is on", () => {
		expect(find("hello", "Hello HELLO hello", "text")).toEqual(["Hello", "HELLO", "hello"]);
		expect(find("hello", "Hello HELLO hello", "text", { matchCase: true })).toEqual(["hello"]);
	});

	it("matches text, layer names and attributes as plain substrings", () => {
		expect(find("cat", "concatenate", "text")).toEqual(["cat"]);
		expect(find("hero", "Hero section", "name")).toEqual(["Hero"]);
		expect(find("example", "https://example.com/a", "attribute")).toEqual(["example"]);
	});

	it("treats regex characters literally", () => {
		expect(find("a.b", "axb a.b", "text")).toEqual(["a.b"]);
		expect(find("(x)", "f(x) and x", "text")).toEqual(["(x)"]);
	});

	it("finds a no-break space where the query has a space", () => {
		expect(find("get started", "Get\u00a0started today", "text")).toEqual(["Get\u00a0started"]);
	});

	it("finds plain text without a regex exactly where the regex would", () => {
		const regexFind = (text: string, value: string, matchCase: boolean) => {
			const source = text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/ /g, "[ \u00a0]");
			return [...value.matchAll(new RegExp(source, matchCase ? "g" : "gi"))].map((match) => match.index);
		};
		const texts = ["k", "K", "s", "i", "ss", "a b", "#FFF", "8px", "aa", "é", "Ä", "\u00a0"];
		const value = "K k \u212a ſ ı İ ß SS aaa a\u00a0b A B #fff #FfF 8PX é É ä Ä \u00a0 😀 a";
		for (const text of texts) {
			for (const matchCase of [false, true]) {
				const starts = new SearchQuery(text, { matchCase }).findAll(value, "text").map(({ start }) => start);
				expect([text, matchCase, starts]).toEqual([text, matchCase, regexFind(text, value, matchCase)]);
			}
		}
	});

	it("finds nothing for an empty query", () => {
		const query = new SearchQuery("");
		expect(query.isEmpty).toBe(true);
		expect(query.findAll("anything", "text")).toEqual([]);
	});
});

describe("style boundaries", () => {
	it("matches a whole CSS value token, never part of one", () => {
		expect(find("1px", "0 1px 2px", "style")).toEqual(["1px"]);
		expect(find("1px", "11px", "style")).toEqual([]);
		expect(find("1px", "1px1", "style")).toEqual([]);
		expect(find("red", "darkred", "style")).toEqual([]);
		expect(find("red", "1px solid red", "style")).toEqual(["red"]);
	});

	it("treats commas, parentheses, slashes and quotes as boundaries", () => {
		expect(find("10px", "calc(10px + 2px)", "style")).toEqual(["10px"]);
		expect(find("0", "rgb(0,0,0)", "style")).toEqual(["0", "0", "0"]);
		expect(find("16px", "16px/1.5 Inter", "style")).toEqual(["16px"]);
		expect(find("Inter", "'Inter', sans-serif", "style")).toEqual(["Inter"]);
	});

	it("needs no boundary next to an edge that is itself a separator", () => {
		expect(find(", ", "a, b", "style")).toEqual([", "]);
		expect(find("(", "var(--x)", "style")).toEqual(["("]);
	});

	it("doesn't match inside a token reference's name", () => {
		expect(find("primary", "var(--primary)", "style")).toEqual([]);
	});

	it("finds a boundary match that overlaps a rejected one", () => {
		const value = "aaa aa";
		const ranges = new SearchQuery("aa").findAll(value, "style");
		expect(ranges).toEqual([{ start: 4, end: 6 }]);
	});
});

describe("data boundaries", () => {
	it("matches whole identifiers in a data path", () => {
		expect(find("title", "item.title", "data")).toEqual(["title"]);
		expect(find("title", "item.subtitle", "data")).toEqual([]);
		expect(find("title", "item.title_long", "data")).toEqual([]);
		expect(find("price", "$price", "data")).toEqual([]);
		expect(find("item.title", "item.title", "data")).toEqual(["item.title"]);
	});
});

describe("whole-value kinds", () => {
	it("matches a class or tag only as the whole value", () => {
		expect(find("btn", "btn-primary", "class")).toEqual([]);
		expect(find("btn", "BTN", "class")).toEqual(["BTN"]);
		expect(find("h1", "h1", "tag")).toEqual(["h1"]);
		expect(find("h", "h1", "tag")).toEqual([]);
	});
});

describe("whole value", () => {
	it("restricts the listed kinds to matches that are the whole value", () => {
		const options = { wholeValue: ["attribute", "style"] as FieldKind[] };
		expect(find("/about", "/about-us", "attribute", options)).toEqual([]);
		expect(find("/about", "/About", "attribute", options)).toEqual(["/About"]);
		expect(find("Inter", "Inter, sans-serif", "style", options)).toEqual([]);
		expect(find("Inter", "Inter", "style", options)).toEqual(["Inter"]);
		expect(find("about", "about us", "text", options)).toEqual(["about"]);
	});
});

describe("whole url", () => {
	it("restricts style matches to a whole url() argument", () => {
		const options = { wholeUrl: true };
		expect(find("/a.png", "url('/files/a.png')", "style", options)).toEqual([]);
		expect(find("files/a.png", "url(/files/a.png)", "style", options)).toEqual([]);
		expect(find("/a.png", 'url("/a.png"), url( /a.png )', "style", options)).toEqual(["/a.png", "/a.png"]);
		expect(find("/a.png", "/a.png", "style", options)).toEqual([]);
		expect(find("/a.png", "/a.png", "attribute", options)).toEqual(["/a.png"]);
	});

	it("takes a quoted url() up to its closing quote, whatever it holds", () => {
		const options = { wholeUrl: true, matchCase: true };
		const hero = 'url("/files/hero (1).png")';
		expect(find("/files/hero (1).png", hero, "style", options)).toEqual(["/files/hero (1).png"]);
		expect(find("/files/hero (1", hero, "style", options)).toEqual([]);
		const query = new SearchQuery("/files/hero (1", options);
		expect(replaceAll(query, hero, "style", "/files/new.png")).toBe(hero);
		const withQuery = "url('/files/a.png?v=2#top')";
		expect(find("/files/a.png", withQuery, "style", options)).toEqual([]);
		expect(find("/files/a.png?v=2#top", withQuery, "style", options)).toEqual(["/files/a.png?v=2#top"]);
	});
});

describe("css urls", () => {
	const urls = (value: string) => cssUrls(value).map(({ start, end }) => value.slice(start, end));

	it("read a quoted argument up to its closing quote, past escaped quotes", () => {
		expect(urls('url("/files/hero (1).png")')).toEqual(["/files/hero (1).png"]);
		expect(urls("url( '/files/it\\'s here.png' )")).toEqual(["/files/it\\'s here.png"]);
		expect(urls('url("/files/say \\"hi\\".png")')).toEqual(['/files/say \\"hi\\".png']);
		expect(urls(`url('/files/a "b" (c).png')`)).toEqual(['/files/a "b" (c).png']);
	});

	it("read an unquoted argument up to its closing parenthesis, without the spaces around it", () => {
		expect(urls("url( /files/a.png?v=2#top )")).toEqual(["/files/a.png?v=2#top"]);
		expect(urls("url(/files/a\\(1\\).png) center / cover")).toEqual(["/files/a\\(1\\).png"]);
	});

	it("find every url() in a value, and none left open, empty or inside another name", () => {
		const value = `url("/a.png?x=(1)#y"), linear-gradient(#fff, #000), URL('/b.png')`;
		expect(urls(value)).toEqual(["/a.png?x=(1)#y", "/b.png"]);
		expect(urls(`url("/a.png url(/b.png)")`)).toEqual(["/a.png url(/b.png)"]);
		const notUrls = ['url("/a.png', "url('/a.png' x)", "url(/a.png", "url()", 'url("")', "myurl(/a.png)"];
		for (const value of notUrls) expect(urls(value)).toEqual([]);
	});
});

describe("required tokens", () => {
	it("are CSS tokens of every value a bounded query matches", () => {
		const cases: [QueryInput, FieldKind, string, Partial<SearchOptions>?][] = [
			["8px", "style", "calc(8PX + 1vw)"],
			["rgba(0, 0, 0, 0.1)", "style", "0 1px RGBA(0,\u00a00, 0, 0.1)"],
			["/files/a.png", "style", "url('/files/a.png')", { wholeUrl: true }],
			[{ token: "brand" }, "style", "var( --brand , #fff)"],
			["btn-primary", "class", "BTN-PRIMARY"],
			["/about us", "attribute", "/About\u00a0us", { wholeValue: ["attribute"] }],
		];
		for (const [input, kind, value, options] of cases) {
			const query = new SearchQuery(input, options);
			expect(query.findAll(value, kind)).not.toEqual([]);
			expect(cssTokens(value)).toEqual(expect.arrayContaining(query.requiredTokens(kind)));
			expect(query.requiredTokens(kind).length).toBeGreaterThan(0);
		}
	});

	it("are none where a match may cut a token", () => {
		expect(new SearchQuery("cat").requiredTokens("text")).toEqual([]);
		expect(new SearchQuery("title").requiredTokens("data")).toEqual([]);
		expect(new SearchQuery("8px", { regex: true }).requiredTokens("style")).toEqual([]);
	});
});

describe("whole word", () => {
	it("adds word boundaries for every kind", () => {
		expect(find("cat", "concatenate", "text", { wholeWord: true })).toEqual([]);
		expect(find("cat", "the cat sat", "text", { wholeWord: true })).toEqual(["cat"]);
		expect(find("cat", "cat.", "text", { wholeWord: true })).toEqual(["cat"]);
		expect(find("hero", "hero-section", "name", { wholeWord: true })).toEqual(["hero"]);
		expect(find("café", "cafés", "text", { wholeWord: true })).toEqual([]);
	});
});

describe("regex", () => {
	it("doesn't enforce kind boundaries", () => {
		expect(find("1px", "11px", "style", { regex: true })).toEqual(["1px"]);
		expect(find("\\d+px", "10px 20px", "style", { regex: true })).toEqual(["10px", "20px"]);
		expect(find("btn", "btn-primary", "class", { regex: true })).toEqual(["btn"]);
	});

	it("ignores case unless match case is on", () => {
		expect(find("h(i)", "Hi hi", "text", { regex: true })).toEqual(["Hi", "hi"]);
		expect(find("h(i)", "Hi hi", "text", { regex: true, matchCase: true })).toEqual(["hi"]);
	});

	it("reports an invalid regex instead of throwing, without repeating the pattern", () => {
		const query = new SearchQuery("(unclosed", { regex: true });
		expect(query.error).toBeTruthy();
		expect(query.error).not.toContain("/(unclosed/");
		expect(query.isEmpty).toBe(true);
		expect(query.findAll("(unclosed", "text")).toEqual([]);
	});

	it("finds the empty places a pattern of anchors and lookarounds matches, without looping", () => {
		const ranges = (input: string, value: string) =>
			new SearchQuery(input, { regex: true }).findAll(value, "text").map(({ start, end }) => [start, end]);
		expect(ranges("^", "hello")).toEqual([[0, 0]]);
		expect(ranges("$", "hello")).toEqual([[5, 5]]);
		expect(ranges("\\b", "a bc")).toEqual([
			[0, 0],
			[1, 1],
			[2, 2],
			[4, 4],
		]);
		expect(ranges("(?=a)", "aba")).toEqual([
			[0, 0],
			[2, 2],
		]);
	});

	it("skips empty matches of a pattern that can also match text, so a* doesn't insert everywhere", () => {
		expect(find("a*", "baa", "text", { regex: true })).toEqual(["aa"]);
		expect(find("x?", "abc", "text", { regex: true })).toEqual([]);
	});

	it("still applies whole word", () => {
		expect(find("ca.", "cat concat", "text", { regex: true, wholeWord: true })).toEqual(["cat"]);
	});
});

describe("token queries", () => {
	const token = { token: "brand-1" };

	it("matches var(--name), with or without a fallback", () => {
		expect(find(token, "var(--brand-1)", "style")).toEqual(["var(--brand-1)"]);
		expect(find(token, "var(--brand-1, #fff)", "style")).toEqual(["var(--brand-1, #fff)"]);
		expect(find(token, "var( --brand-1 )", "style")).toEqual(["var( --brand-1 )"]);
		expect(find(token, "0 1px var(--brand-1, rgb(0, 0, 0))", "style")).toEqual([
			"var(--brand-1, rgb(0, 0, 0))",
		]);
	});

	it("matches a fallback that is itself a token reference", () => {
		const value = "var(--brand-1, var(--other, rgb(0, 0, 0)))";
		expect(find(token, value, "style")).toEqual([value]);
		expect(find({ token: "other" }, value, "style")).toEqual(["var(--other, rgb(0, 0, 0))"]);
	});

	it("doesn't match another token whose name starts the same", () => {
		expect(find(token, "var(--brand-10)", "style")).toEqual([]);
	});

	it("matches in styles only", () => {
		expect(find(token, "var(--brand-1)", "text")).toEqual([]);
		expect(find(token, "var(--brand-1)", "attribute")).toEqual([]);
	});

	it("is case-sensitive, like CSS custom properties", () => {
		expect(find(token, "var(--BRAND-1)", "style")).toEqual([]);
	});
});

describe("replacement text", () => {
	it("inserts plain replacements literally", () => {
		const query = new SearchQuery("price", { preserveCase: false });
		expect(replaceAll(query, "price", "text", "$& $1 $$")).toBe("$& $1 $$");
	});

	it("expands $1, $<name> and $& in regex mode", () => {
		const groups = new SearchQuery("(\\d+)px", { regex: true });
		expect(replaceAll(groups, "4px 8px", "style", "$1rem")).toBe("4rem 8rem");
		const named = new SearchQuery("(?<size>\\d+)px", { regex: true });
		expect(replaceAll(named, "4px", "style", "$<size>em")).toBe("4em");
		const whole = new SearchQuery("\\w+", { regex: true, preserveCase: true });
		expect(replaceAll(whole, "Hi there", "text", "[$&]")).toBe("[Hi] [there]");
	});

	it("inserts at an empty match, e.g. a prefix at ^", () => {
		expect(replaceAll(new SearchQuery("^", { regex: true }), "Sale", "text", "» ")).toBe("» Sale");
		expect(replaceAll(new SearchQuery("$", { regex: true }), "Sale", "name", " (old)")).toBe("Sale (old)");
	});

	it("expands each occurrence against its own match", () => {
		const query = new SearchQuery("(a)(\\d)", { regex: true });
		expect(replaceAll(query, "a1 a2 a3", "text", "$2$1")).toBe("1a 2a 3a");
	});

	it("preserves the case of the matched text and name", () => {
		const query = new SearchQuery("hello");
		expect(replaceAll(query, "hello Hello HELLO hElLo", "text", "world")).toBe("world World WORLD world");
		expect(replaceAll(query, "Hello", "name", "big world")).toBe("Big world");
		expect(replaceAll(query, "hello", "text", "World")).toBe("world");
	});

	it("treats a single capital letter as capitalised, not all caps", () => {
		expect(replaceAll(new SearchQuery("i"), "I", "text", "we")).toBe("We");
	});

	it("keeps the replacement as typed when the match has no letters", () => {
		expect(replaceAll(new SearchQuery("2024"), "2024", "text", "Next Year")).toBe("Next Year");
	});

	it("doesn't preserve case when turned off, in regex mode or outside text and names", () => {
		expect(replaceAll(new SearchQuery("hello", { preserveCase: false }), "Hello", "text", "world")).toBe(
			"world",
		);
		expect(replaceAll(new SearchQuery("hello", { regex: true }), "Hello", "text", "world")).toBe("world");
		expect(replaceAll(new SearchQuery("red"), "RED", "style", "blue")).toBe("blue");
		expect(replaceAll(new SearchQuery("btn"), "BTN", "class", "button")).toBe("button");
	});

	it("inserts a token reference into styles only", () => {
		const query = new SearchQuery("#ff0000");
		const range = { start: 0, end: 7 };
		expect(query.replacementText("#ff0000", "style", range, { token: "brand" })).toBe("var(--brand)");
		expect(query.replacementText("#ff0000", "text", range, { token: "brand" })).toBeNull();
	});

	it("repoints one token to another", () => {
		const query = new SearchQuery({ token: "old" });
		expect(replaceAll(query, "0 0 4px var(--old, #000)", "style", "var(--new)")).toBe("0 0 4px var(--new)");
	});
});

describe("snippet", () => {
	it("keeps context around the hit and collapses whitespace", () => {
		const value = "a".repeat(40) + " the   hit\n here " + "b".repeat(40);
		const start = value.indexOf("hit");
		const { before, hit, after } = snippet(value, { start, end: start + 3 }, 8);
		expect(before).toBe("…a the ");
		expect(hit).toBe("hit");
		expect(after).toBe(" here b…");
	});

	it("adds no ellipsis at the ends of the value", () => {
		expect(snippet("a hit", { start: 2, end: 5 })).toEqual({ before: "a ", hit: "hit", after: "" });
	});
});
