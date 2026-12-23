# Page markup

Read and change a page's blocks as markup, the line format Builder's AI works in, instead of block JSON. A page that
stored as 60 kB of block JSON reads in about 30 kB of markup, and an edit sends only what changes, never the whole tree.

| Method (POST for edits) | MCP tool | Does |
| --- | --- | --- |
| `builder.page_markup.read_page` with `page`, optional `ref` | `read_page` | The draft as markup: style sets, then each block with its `@ref`. Past 45 kB an outline without styles; `ref` reads one block in full. |
| `builder.page_markup.edit_page` with `page`, `ops` | `edit_page` | Runs an edit script on the draft. Ops that apply are saved; the reply names each failure and the refs of added blocks. |
| `builder.page_markup.write_page` with `page`, `markup` | `write_page` | Replaces the whole draft. For a new page (create the `Builder Page` first) or a full redesign. A page that had blocks is snapshotted first; the reply names the snapshot and lists the blocks with their refs. |

All three work on the draft: publish as `SKILL.md` says. `edit_page` and `write_page` refuse while Builder's AI is
editing the same page. Two changes reach visitors at once: `repeat(key=[…])` items written inline become the page's
data script (`write_page` refuses them on a page that has one), and `props(…)` on an instance of a component that
declares no props declares them on the component, on every page that embeds it.

## The format

One block per line; two-space indentation nests a child.

```
$body {font-size:17px;line-height:1.6;color:$acme-muted}
@k3x9 section.hero [id=menu] {display:flex;gap:24px;padding:120px 48px} m{padding:64px 20px} // Hero
  h1 "Slow mornings" {font-size:88px;line-height:.95} m{font-size:44px}
  p $body "Breakfast from seven, in the old bakery on Chapel Road."
  a.btn [href=/book] "Book a table" {padding:14px 32px;transition:all .2s ease} :hover{opacity:.85}
```

- `@ref` is an existing block's handle (a prefix of its `blockId`). New blocks have none. It is not an HTML id or a
  selector: scripts select a class, or an `[id=x]` you set.
- A line opens with the tag (a `div` when left out) and its `.classes`. The block's text, inline HTML included, goes
  in double quotes on the same line, with JSON escapes: `h1 "Slow mornings" {…}`, never on a line of its own.
- `{…}` holds real CSS for every screen; `t{…}` (tablet) and `m{…}` (mobile) override it. `:hover{…}`, `:focus{…}`
  and other states style that state, also as `m:hover{…}`. Lengths carry units. `$name` inside a value is the token
  `var(--name)`: a token's handle is its document name.
- `[attrs]`: `[href=/menu target=_blank alt="Two words"]`; a bare `[required]` is set empty.
- `$name {…} m{…}` on its own line defines a style set; `$name` on a block spreads it under the block's own
  declarations. Give every repeated look (cards, body copy, buttons) a set. Sets are notation only: each block stores
  its full styles. An edit script may use the sets its page's last `read_page` showed.
- `icon(arrow-right) {width:20px;height:20px}` is a Lucide icon.
- `div use(<component>)` embeds a Builder Component; `props(name=value)` sets the instance's props; `of(<id>)` on an
  instance's child names the component block it mirrors (`reference/components.md`).
- `bind(text=title src=image)` binds text or an attribute to data, `if(key)` renders the block only when the key is
  truthy, and `repeat(key)` repeats the block's one child for each record under that page-data key
  (`reference/data-and-scripts.md`).
- A closing `// Name` labels the block in the editor's layers panel.
- There are no selectors or stylesheet rules: every line is one block, and its `t{}`/`m{}` overrides go on its line.
- `write_page` takes the style sets first, then one root block at column 0:
  `div {display:flex;flex-direction:column;align-items:center;background-color:…} // body`, whose children are the
  page's full-width sections.

## Edit scripts

One op per line, applied in order:

```
@ref <segments>             patch the block: styles and attrs merge; text, classes and tag replace;
                            `prop:` with no value removes a style, [-attr] an attribute; // Name renames.
                            Several @refs on one line take the same patch.
add @parent [n]             the new blocks indented below go into @parent (at index n, else last)
add after @ref | add before @ref
replace @ref                its new version indented below
move @ref to @parent [n] | move @ref after @ref | move @ref before @ref
remove @ref [@ref ...]
$name {css}                 a style set for the lines after it
```

```
@h2x7 "Baked this week" {font-size:56px} m{font-size:36px}
@p9qa @p9qb {color:$crumb-muted}
add after @h2x7
  p $body "Country loaf on Thursdays, seeded rye on Fridays."
remove @old1 @old2
```

Put every change of a round in one script. A whole section with its children is one `add`. The reply counts the ops
that applied, names each failure by line, and lists added blocks with their refs, so the next script can target them.
It also flags blocks pinned to the page by `position:absolute`, sections that render empty, blank headings, and more
than one small uppercase label over a heading.

## Not in markup

- Page JS and CSS: a `Builder Client Script` linked in the page's `client_scripts` (`reference/data-and-scripts.md`).
  Never a `script` or `style` element in a block.
- The data script, `head_html`, page settings: fields of the `Builder Page`, written as documents.
- Tokens: `Builder Token` documents, created before the markup that uses them.
