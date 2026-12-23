---
name: frappe-builder
description: Manage a Frappe Builder website from outside the editor when the site runs the Builder app. Use to create, edit or publish Builder pages and components, retheme, add data-driven or dynamic-route pages, forms and page scripts.
---

# Frappe Builder

A Builder site is a set of documents: `Builder Page` (a block tree in `blocks` = live and `draft_blocks` = draft), `Builder Component` (a block tree pages embed as instances), `Builder Token` (colour and font variables), `Builder Client Script` (page JS/CSS files) and `Builder Settings` (home page, site-wide code). Every step here is a document read or write, or a whitelisted method, so it works the same from the site's assistant, MCP or frappectl. The user needs the Website Manager role; creating a DocType (for forms) needs System Manager.

With a shell, read `reference/cli.md` first: `scripts/builder.py` in this skill's directory signs in, lints and pushes trees, builds component instances and copies pages between sites.

## 1. Edit loop

- **Work on a page in markup** (`reference/markup.md`): `builder.page_markup.read_page`, `edit_page` and `write_page` (on an MCP server, the tools of those names) read and change its draft as lines of markup, with Builder's checks, instead of its block JSON. Before you build or redesign a page, read `reference/design.md` and settle the direction it asks for.
- A page's tree is `draft_blocks`, or `blocks` while the draft is empty; a component's is `block`. Each is JSON stored as a string: write the whole tree back to `draft_blocks` (or `block`) together with the `modified` value you read. If someone saved in between, the write fails instead of overwriting them: read again and merge.
- Before a page's first edit, call its `create_manual_snapshot` method with a `label`. To roll back, call `restore_snapshot` with that `Builder Snapshot`'s name: it puts the tree back into the draft.
- Ask the human to close editor tabs on the page before you write and reload them after: an open tab saves its old tree over your draft on its next edit.
- A new page: create a `Builder Page` with `page_title` and `route`, and build it as section 2 says.
- Lint after each write: `builder.lint.lint_page` with `page` checks the draft tree, `head_html`, `body_html` and linked CSS against the site's tokens and components; `builder.lint.lint_component` with `component` checks a definition. Fix every error, and fix each warning or tell the human why it stays. From a shell, `builder.py push` lints first.
- Preview a draft: `builder.api.get_page_preview_html` with `page` renders it with the live data script and scripts. An error there is the error visitors would get. Look at it too: a screenshot at desktop and mobile (on frappe.page, `screenshot_page`) after each build or change shows what markup can't.
- Publish a page with its `publish` method; it returns the route. Over REST, POST `/api/resource/Builder Page/<name>` with `{"run_method": "publish"}` in the JSON body.
- The site's root (`/`) serves the page whose route is Builder Settings `home_page`. Publishing the site's only live page makes it the home page when nothing else answers `/`; to change it, set `home_page` to another live page's route.

Only a page's block tree has a draft; visitors see it after publish. Everything else is live when saved: a page's data script and fields, client scripts, tokens, Builder Settings, and component saves (unpinned instances change at once; `builder.api.sync_component` then rewrites the live blocks of every page that embeds the component).

Done when lint reports no errors, a screenshot of the preview (or the live route, for live writes) shows the change at desktop and mobile, and the human knows what is live and what is still a draft.

## 2. Build for the editor

The human keeps editing what you build in Builder's editor, so build it from Builder's own parts. The test: opened in the editor, the page looks as it does live, minus what its scripts do.

- **Content is blocks.** Every text, image, link and button a visitor sees is a block the editor can select: text in a text element, repeated items as blocks or a repeater. A script adds behaviour to those blocks and creates only decoration, such as a canvas behind them.
- **Style is block styles.** `baseStyles`, `tabletStyles` and `mobileStyles`, with state keys for hover, press, focus and pseudo-elements (`reference/blocks.md`). A CSS client script holds only what a block can't: `@keyframes`, styles for elements a script creates, `prefers-reduced-motion`. It leaves each block's colour, spacing, size, layout and type to the block and has no `!important`: the canvas doesn't load page CSS, so an override there hides later style edits from visitors.
- **Colours and fonts are tokens.** On a site that has pages, read one first and reuse its tokens, fonts, widths and components. A new look starts with its tokens: each brand colour and font a `Builder Token`, used as `var(--<name>)`. A raw hex is for a one-off shade.
- **Code is a client script.** JS and CSS of any size go in a `Builder Client Script` linked in the page's `client_scripts` (`reference/data-and-scripts.md`): the editor lists and edits it, and each save serves visitors a fresh copy. `head_html` and `body_html` are for meta tags and third-party embeds.
- **A solved problem is a library.** For 3D, charts, maps, physics or sound, load the well-known open-source library from a CDN (`reference/data-and-scripts.md`): three.js for 3D, Chart.js for charts, Leaflet for maps, Matter.js for physics, Tone.js for sound. It draws into a block the page sizes, and the text stays in blocks. A toggle, a reveal on scroll or a scroll-snap carousel is a few lines of your own.
- **A repeated tree is a component.** A section used once is blocks on the page. Make it a component when the same tree repeats, on this page or across pages, and no existing one fits. A component gets a prop only for what the editor can't edit on an instance or a script reads (`reference/components.md`).

## 3. Traps

- **All block text, attributes, component scripts and styles, `head_html` and `canonical_url` render through Jinja.** `{{ }}` and `{% %}` are evaluated live and shown raw in the editor. `{#` fails the page unless inside `{% raw %}`; `.__` fails it even there, so move such code into a `Builder Client Script`.
- **A data-script exception, a missing nested binding, or a dict where a repeater wants a list 500s the page.** `reference/data-and-scripts.md`.
- **Routes shadow everything.** A Builder route wins over every other website route; a root catch-all like `/:slug` captures `/login` and the editor at `/builder`.
- **Bound values render as raw HTML.** Strip or escape visitor-submitted text in the data script.

## Reference

- `reference/markup.md`: reading and changing a page as markup, and edit scripts.
- `reference/design.md`: direction, craft rules, layout systems, imagery, pages you play with, AI tells.
- `reference/blocks.md`: block JSON, styles, breakpoints, tokens, bindings, repeaters, visibility.
- `reference/data-and-scripts.md`: data scripts on both executors, dynamic routes, client scripts and load order, forms that save.
- `reference/components.md`: building components, instances and overrides, the editor sandbox, pins and sync. `examples/tabs/` is a working component.
- `reference/live-and-cached.md`: when a live change doesn't show.
- `reference/cli.md`: working from a shell: signing in, `scripts/builder.py`, local benches and tunnels.
