# Host modules

A trusted plugin imports `builder`, `vue`, `pinia`, `vue-router`, `frappe-ui`, `frappe-ui/editor` and `frappe-ui/list` by their bare names. The editor page's import map resolves each name to one of these modules, so a plugin shares the editor's own instances.

| File                                           | Bare name          | What it gives                                                                                                        |
| ---------------------------------------------- | ------------------ | -------------------------------------------------------------------------------------------------------------------- |
| [`builder.ts`](./builder.ts)                   | `builder`          | The editor API: the surface registries, the stores, `blockController`, `Block`, `lucideIcon` and the block inserters |
| [`vue.ts`](./vue.ts)                           | `vue`              | The editor's Vue                                                                                                     |
| [`pinia.ts`](./pinia.ts)                       | `pinia`            | The editor's pinia                                                                                                   |
| [`vue-router.ts`](./vue-router.ts)             | `vue-router`       | The editor's vue-router, so `useRouter()` in a plugin gives the editor's router                                      |
| [`frappe-ui.ts`](./frappe-ui.ts)               | `frappe-ui`        | The editor's frappe-ui                                                                                               |
| [`frappe-ui-editor.ts`](./frappe-ui-editor.ts) | `frappe-ui/editor` | The editor's frappe-ui text editor, built on TipTap                                                                  |
| [`frappe-ui-list.ts`](./frappe-ui-list.ts)     | `frappe-ui/list`   | The editor's frappe-ui list: the table Frappe's own list views use                                                   |

Every other module under `src/` is reachable as `builder/internal/<path>`, with no promise: a `.ts` module drops its suffix, and a `.vue` module keeps it. `main.ts` is left out, because it would start a second app.

`frontend/vite/hostModules.mjs` makes each module a build entry and writes the import map. An entry per module would make the bundler split the editor much more finely, so the editor would load several times as many files at startup. So the plugin first runs a quiet build without the internal entries, and pins each module to the chunk that build gives it. Each internal entry then only re-exports from the editor's usual chunks, and the editor loads what it loaded before.

An import map loads scripts, not stylesheets. Thus a shared module cannot get its CSS from the import that Vite writes for it. Instead, each module in the table imports `builder-css/<name>`, a CSS loader that the build writes. The import map of the editor page gives each loader its bare name. The loader links the CSS that the editor page does not already link, and waits until that CSS loads.

Each CSS file has its own small module, so the browser links a CSS file one time. Only plugins import these modules, so an editor without plugins does not load this CSS. A module that you add to `HOST_MODULES` gets its loader automatically. In the dev server, `builder-css/<name>` is an empty module, because the dev server adds CSS from the module code.

`builder.ts` is the stable surface. A change to its exports breaks plugins, so keep `frontend/plugin-sdk/types/builder.d.ts` in step with it.

To write a plugin, read [the SDK guide](../../plugin-sdk/README.md).
