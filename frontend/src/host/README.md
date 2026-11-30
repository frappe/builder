# Host modules

A trusted plugin imports `builder`, `vue`, `pinia`, `frappe-ui`, `frappe-ui/editor` and `frappe-ui/list` by their bare names. The editor page's import map resolves each name to one of these modules, so a plugin shares the editor's own instances.

| File                                           | Bare name          | What it gives                                                                                                        |
| ---------------------------------------------- | ------------------ | -------------------------------------------------------------------------------------------------------------------- |
| [`builder.ts`](./builder.ts)                   | `builder`          | The editor API: the surface registries, the stores, `blockController`, `Block`, `lucideIcon` and the block inserters |
| [`vue.ts`](./vue.ts)                           | `vue`              | The editor's Vue                                                                                                     |
| [`pinia.ts`](./pinia.ts)                       | `pinia`            | The editor's pinia                                                                                                   |
| [`frappe-ui.ts`](./frappe-ui.ts)               | `frappe-ui`        | The editor's frappe-ui                                                                                               |
| [`frappe-ui-editor.ts`](./frappe-ui-editor.ts) | `frappe-ui/editor` | The editor's frappe-ui text editor, built on TipTap                                                                  |
| [`frappe-ui-list.ts`](./frappe-ui-list.ts)     | `frappe-ui/list`   | The editor's frappe-ui list: the table Frappe's own list views use                                                   |

Every other module under `src/` is reachable as `builder/internal/<path>`, with no promise: a `.ts` module drops its suffix, and a `.vue` module keeps it. `main.ts` is left out, because it would start a second app.

`frontend/vite/hostModules.mjs` makes each module a build entry and writes the import map. An entry per module would make the bundler split the editor much more finely, so the editor would load several times as many files at startup. So the plugin first runs a quiet build without the internal entries, and pins each module to the chunk that build gives it. Each internal entry then only re-exports from the editor's usual chunks, and the editor loads what it loaded before.

An import map loads scripts, not stylesheets, so a shared module cannot get its CSS from the import that Vite writes for it. The editor page lists, in `<script type="application/json" id="builder-host-css">`, the CSS of each module in the table that the page does not already link. When a plugin first imports one of these modules, the module links its CSS from that list. An editor without plugins does not load this CSS. The Vite dev server adds CSS from the module code, so the list is necessary only in a production build.

`builder.ts` is the stable surface. A change to its exports breaks plugins, so keep `frontend/plugin-sdk/types/builder.d.ts` in step with it.

To write a plugin, read [the SDK guide](../../plugin-sdk/README.md).
