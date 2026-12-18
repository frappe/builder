# frappe-builder-plugin-sdk

The build tooling for trusted Frappe Builder plugins.

A trusted plugin is a Vue plugin that the Builder editor loads into its own app. The plugin imports `builder`, `vue`, `pinia`, `frappe-ui`, `frappe-ui/editor` and `frappe-ui/list` from the editor, so this package has no runtime code. It gives a plugin project:

- the Vite plugin that builds a package Builder can load, and serves the plugin to the editor in development
- the types of the `builder` module
- the `builder-plugin create` and `builder-plugin package` commands
- a GitHub workflow that publishes each release for Builder Hub

A plugin runs with the access of each user who opens the editor. Only a System Manager or a Website Manager can install one.

## Create a plugin

```sh
npx frappe-builder-plugin-sdk create my-plugin
```

The command asks for a name, a publisher, a description, the Builder URL and a copyright holder. Then it writes a project with a sample left panel tab.

## Ship a plugin with a Frappe app

```sh
npx frappe-builder-plugin-sdk create --app apps/my_app
```

The command writes the project into the app's source folder, for example `apps/my_app/my_app/seo-tools`. Then it changes two files of the app:

- `hooks.py` gets `builder_plugins = ["seo-tools"]`. This hook tells Builder which folders hold plugins.
- The root `package.json` gets a `build:seo-tools` script, and `build` runs it. `bench build` runs the root `build` script, so it also builds the plugin.

The build goes into `my_app/public/builder_plugins/seo-tools`, and the app's `.gitignore` gets that folder. So the build ships as the app's other assets do, and `/assets/my_app/` serves it.

To use a different folder name, give it after `--app`: `create --app apps/my_app seo`.

Commit the project, but not the build. When the editor opens, Builder lists the plugin from the build that the app ships. A new plugin starts disabled, so a manager approves it before it runs. A new build applies on the next editor load. The plugin goes when the app is uninstalled. An app's plugin does not use Builder Hub, so the project has no release workflow.

## The entry module

The default export of `src/main.ts` is a Vue plugin. Builder calls `install(app, context)` once, before the editor shows:

```ts
import { leftPanelTabs, lucideIcon, useBuilderStore, type PluginContext } from "builder";
import type { App } from "vue";
import Panel from "./Panel.vue";

export default {
	install(_app: App, context: PluginContext) {
		leftPanelTabs.register({
			name: "seo",
			label: "SEO",
			icon: lucideIcon("lucide-search"),
			component: Panel,
		});
		context.setOpenHandler(() => (useBuilderStore().leftPanelActiveTab = "seo"));
	},
};
```

`builder` gives:

| Export                                                                                          | What it gives                                                                      |
| ----------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `leftPanelTabs`, `toolbarItems`, `blockContextMenuOptions`, `propertySections`, `settingsItems` | The registries of the editor surfaces. `register` answers with its own unregister. |
| `blockTemplates`                                                                                | Block templates in the Block Templates panel. `getBlock()` gives the block to insert. |
| `dashboardItems`                                                                                | Views of the dashboard, beside All Pages. Each opens at `/dashboard/<name>`.      |
| `setDashboardItemHeader(getter)`                                                                | The header of a dashboard item's view. See [A dashboard item](#a-dashboard-item)  |
| `usePageStore`, `useCanvasStore`, `useBuilderStore`                                             | The editor's stores                                                                |
| `blockController`, `Block`                                                                      | The selected blocks, and the block tree                                            |
| `lucideIcon(name)`                                                                              | Any lucide icon, as a component for an `icon` field                                |
| `insertBlock(options)`, `startBlockDrag(event, options)`                                        | Put a new block on the page, on click or by dragging it onto the canvas            |
| `AIChatPanel`                                                                                   | Bob's chat panel, for a plugin's own view. See [The chat panel](#the-chat-panel)   |
| `sharePluginScreen(screenContext, home?)`                                                       | Tell Bob and agents outside Builder what the view shows. See [What the user's screen shows](#what-the-users-screen-shows) |
| `StylePropertyControl`, `AttributePropertyControl`, `BasePropertyControl`                       | The controls of the property panel, for a plugin's section                     |
| `OptionToggle`, `ColorInput`, `RangeInput`                                                      | The widgets those controls draw instead of a text input                            |

The `context` gives:

| Field                                                  | What it gives                                                                   |
| ------------------------------------------------------ | ------------------------------------------------------------------------------- |
| `name`, `label`, `version`                             | The installed plugin                                                         |
| `state.get()`, `state.set(values)`, `state.unset(key)` | Values stored for the user who opens the editor. `set` merges at the top level. |
| `setOpenHandler(handler)`                              | What the Open button in the plugin's details page runs                       |

### A dashboard item

A dashboard item is a view beside All Pages. It opens at `/dashboard/<name>`. Its component gets two props: `path`, the URL segments after `/dashboard/<name>/`, and `navigate(path)`, which opens another path of the item.

```ts
dashboardItems.register({
	name: "notes",
	label: "Notes",
	icon: lucideIcon("lucide-notebook"),
	component: NotesView,
});
```

Builder draws the header of every dashboard item, so all views look the same, on desktop and on a phone. Do not draw a header in the view. Describe it with `setDashboardItemHeader` in the setup of the view:

```vue
<script setup lang="ts">
import { lucideIcon, setDashboardItemHeader } from "builder";

const props = defineProps<{ path: string[]; navigate: (path: string[]) => void }>();

setDashboardItemHeader(() => ({
	crumbs: [{ label: "Notes", path: [] }, { label: note.value?.title ?? "New Note" }],
	actions: [
		{ label: "Reload", icon: lucideIcon("lucide-refresh-cw"), onClick: reload },
		{ label: "More", icon: lucideIcon("lucide-ellipsis"), options: [{ label: "Export", onClick: exportNote }] },
	],
	primaryAction: { label: "Save", onClick: save, loading: isSaving.value },
}));
</script>
```

| Field           | What Builder shows                                                                                                                                       |
| --------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `crumbs`        | Breadcrumbs on desktop. On a phone, the last crumb is the title, and a back button opens the last crumb before it that has a `path`. Default: the item's label |
| `actions`       | Buttons, or menus when they have `options`. An action with an icon is an icon button with a tooltip. On a phone, all actions share one "…" sheet     |
| `primaryAction` | The main button, last and solid. It stays in the header on a phone                                                                                     |

The header follows the values that the getter reads, and goes away when the view unmounts.

The view's own content must fill the area that Builder gives it:

- Use `h-full`, and let your own lists scroll. Builder keeps its header and the phone's tab bar in place.
- Do not use `position: fixed` or a full-screen layer. On a phone, it covers Builder's header and tab bar.
- Switch to a phone layout with `useBuilderStore().isSmallScreen`, true below 1024 pixels, so the view and Builder change at the same width.

### The chat panel

`AIChatPanel` is Bob's chat, without a page. Put it in a view of the plugin, such as a dashboard item:

```vue
<AIChatPanel
	home="blog"
	:suggestions="[{ label: 'List the drafts', prompt: 'List the drafts.' }]">
	<template #actions>
		<Button variant="ghost" size="sm" icon="lucide-x" tooltip="Close" @click="isOpen = false" />
	</template>
</AIChatPanel>
```

| Prop or slot  | What it gives                                                                                          |
| ------------- | ------------------------------------------------------------------------------------------------------ |
| `home`        | Which of the plugin's places the chat lives at. The panel opens the last chat of this home. Default: the plugin's one home |
| `suggestions` | What an empty chat offers. A click puts the suggestion's `prompt` in the composer.                     |
| `placeholder` | The composer's placeholder                                                                             |
| `#actions`    | Buttons at the end of the panel's header                                                               |

The panel fills its container, which needs a height and a width of 300 pixels or more. The user needs write permission on Builder Page.

#### Where the chat lives

A chat's home starts with the plugin's name. Builder adds it, because it knows which plugin registered the view that shows the panel. In the plugin `acme/notes`, `home="drafts"` gives the home `acme/notes:drafts`, and no `home` gives `acme/notes`. The panel must be in a component that the plugin registers, such as a dashboard item, a left panel tab or a settings item, or in a child of one.

The user's chats are global: the panel lists all of them, wherever they live. A chat lives at one home, and moves to the home where the user goes on with it. Builder's own homes are `page:<page id>` and `dashboard`.

#### What the user's screen shows

Call `sharePluginScreen` in the setup of the view, with a function that returns what the view shows. Give `home` when the view is at one of the plugin's homes, as the panel's `home` prop does:

```ts
import { sharePluginScreen } from "builder";

sharePluginScreen(() => ({ entry: entry.value?.name }), "blog");
```

Bob's chat sends the screen with each message. The tab also sends it to Builder one second after it changes, and when the tab gets the focus, so that agents outside Builder can read it.

The screen is a dict of keys that the workspace of the plugin's app takes, in its `screen_keys`. Builder refuses a screen with any other key, or over 4,000 characters of JSON, when it arrives. A plugin without a workspace of its own takes no keys.

#### What Bob gets at the plugin's home

Bob works as in the dashboard. He can read pages, propose new pages and changes on a card, and take one page each turn as his working page. The open workspace tells him its `screen_keys` in words, with a context provider of its own:

```python
class NotesWorkspace(PageWorkspace):
	screen_keys = (*PageWorkspace.screen_keys, "entry")

	@property
	def context_providers(self):
		entry = self.screen_context.get("entry")
		return (EntryScreen(entry), *super().context_providers)
```

An app gives Bob one workspace, through the `builder_agent_workspace` hook in its `hooks.py`:

```python
builder_agent_workspace = "acme_notes.bob.NotesWorkspace"
```

The workspace is a subclass of `builder.ai.agent.workspace.AgentWorkspace`. It works at two levels:

| Level | When | Members |
| --- | --- | --- |
| The app | In every turn, at every home, while the app is installed. An agent outside Builder gets these too | `get_tools()`: the app's tools. `get_guide(page_id)`: what the app is for, how to use its tools, and the turn's page if it is one of the app's. `page_id` is `None` for a turn without a page. Both are class methods |
| The app's home | While a chat is at one of the homes of the app's plugin | `screen_keys` and `context_providers`: the keys of the screen it takes, and what Bob reads about the home, such as those keys in words. `open`, `reply` and `close`: how a turn there starts and ends |

Bob has one system prompt, and the same tools at every home: Builder's, then every installed app's, in the order of the installed apps. His context starts with the home's `context_providers`, then every app's guide. A workspace changes none of these, so a chat keeps its prompt cache when it moves from one home to another.

A workspace that opens at a chat home must be a subclass of `builder.ai.agent.page.workspace.PageWorkspace`. Every turn has Builder's page tools, and they work on its working page. An app without a plugin home can subclass `AgentWorkspace` and give only tools and a guide.

Builder finds the app of a plugin from the plugin's row, or from the app's manifests for a plugin in development.

The `builder_agent_tools` and `builder_agent_context` hooks still work, but they are deprecated. Use one way in an app, not both.

In the editor, use the Chat tab, which is on the open page: `useBuilderStore().leftPanelActiveTab = "Chat"`.

### Every other module

`builder` is the stable entry: Builder keeps it working across releases. Every other module of the editor is reachable too, by its path under `frontend/src/`. A `.ts` module drops its suffix, and a `.vue` module keeps it:

```ts
import usePageStore from "builder/internal/stores/pageStore";
import { getBlockString } from "builder/internal/utils/helpers";
import BlockLayers from "builder/internal/components/BlockLayers.vue";
```

Each one is the editor's own module, so a store or a registry is the same instance the editor uses. These imports carry no promise: a change in Builder can break them, so their types are `any`. When a plugin needs something often, ask for it in `builder`.

frappe-ui works with the user's own session. For example, `createListResource` and `call` reach the site's documents and whitelisted methods, and Frappe checks the user's permissions.

### Styles

The editor loads the plugin's styles before its own. Where a plugin class and an editor class are equally specific, the editor's wins, so a plugin cannot restyle the editor by accident. A more specific rule still wins as usual, so the plugin's own classes beat the editor's base styles. To change a style that the editor sets on a shared component, such as a frappe-ui `Button`, use `!important`, for example `!h-8`.

## The manifest

```json
{
	"v": 1,
	"name": "publisher/plugin",
	"label": "Plugin",
	"description": "What it does.",
	"version": "1.0.0",
	"entry": "main.js",
	"icon": "icon.svg"
}
```

A manifest has no `permissions` field. A plugin runs with the access of the user who opens the editor.

The plugin's details page in **Settings** > **Plugins** shows `DESCRIPTION.md`, written for its users. Without one, it shows `README.md`, which is for developers.

## Develop

1. Set `builderUrl` in `vite.config.ts` to the origin that serves Builder.
2. Run `npm run dev`.
3. In Builder, open **Settings** > **Plugins** and choose **Load dev plugin**. The site must run in developer mode.
4. Paste the URL that Vite prints.

The dev plugin runs until you reload the editor. Vite's hot reload updates its components.

## Package and publish

```sh
npm run build
npm run package -- --tag v1.0.0
```

The package command checks the build against the limits that Builder and Builder Hub use. Then it writes `release/<publisher>-<plugin>-<version>.builderplugin` and prints its SHA-256.

The release workflow does the same on each `v*` tag, and attaches the package to the GitHub release.
