import type Block from "@/block";
import { builderSettings } from "@/data/builderSettings";
import builderTokens from "@/data/builderToken";
import { webPages } from "@/data/webPage";
import router from "@/router";
import useBuilderStore from "@/stores/builderStore";
import useCanvasStore from "@/stores/canvasStore";
import useComponentStore from "@/stores/componentStore.js";
import { __ } from "@/translation";
import { BuilderClientScript, BuilderPage } from "@/types/doctypes";
import type { RestoreChange, SharedRestore } from "@/types/pageVersion";
import getBlockTemplate from "@/utils/blockTemplate";
import { editorDemo } from "@/utils/editorDemo";
import { fp, isMounted, liveOrigin } from "@/utils/frappePage";
import {
	confirm,
	countBlocks,
	generateId,
	getBlockInstance,
	getCopyWithoutParent,
	getErrorMessage,
	getRouteVariables,
} from "@/utils/helpers";
import { createDocumentResource, createListResource, createResource, toast } from "frappe-ui";
import { useTelemetry } from "@framework/ui/telemetry";
import { defineStore } from "pinia";
import { markRaw, nextTick } from "vue";

const { capture } = useTelemetry();

// not the openPageInBrowser tab name, so a detach does not take over the live page tab
const DETACHED_PREVIEW_TAB = "builder-detached-preview";

// a reloaded editor asks here for its detached tab, which replies with postMessage
export const DETACHED_PREVIEW_CHANNEL = "builder-detached-preview";

/** Normalize query values to strings; repeated parameters use the first value. */
function normalizeRouteVariables(values: unknown) {
	if (!values || typeof values !== "object" || Array.isArray(values)) {
		return {};
	}
	const entries = Object.entries(values).map(([key, value]) => [
		key,
		String((Array.isArray(value) ? value[0] : value) ?? ""),
	]);
	return Object.fromEntries(entries) as { [key: string]: string };
}

const usePageStore = defineStore("pageStore", {
	state: () => ({
		routeVariables: <{ [key: string]: string }>{},
		pageData: <{ [key: string]: [] }>{},
		pageName: "Home",
		route: "/",
		selectedPage: <string | null>null,
		pageBlocks: <Block[]>[],
		saveId: null as string | null,
		activePage: <BuilderPage | null>null,
		activePageScripts: <BuilderClientScript[]>[],
		savingPage: false,
		settingPage: false,
		pageLoadToken: 0,
		snapshotsVersion: 0,
		// bumped when an AI turn changes the page's scripts on the server
		scriptsVersion: 0,
		detachedPreview: null as { tab: Window; pageId: string } | null,
	}),
	actions: {
		async setPage(
			pageName: string,
			resetCanvas = true,
			routeParams = null as Record<string, unknown> | null,
		) {
			this.settingPage = true;
			if (!pageName) {
				return;
			}

			// against the last page that actually loaded, so a retry after a failed
			// fetch still counts as opening it
			const switchingPage = pageName !== this.activePage?.name;
			// going from one open page to another keeps the canvas zoom and pan
			const keepViewport = switchingPage && Boolean(this.activePage);
			this.selectedPage = pageName;
			const pageLoadToken = ++this.pageLoadToken;

			const page = await this.fetchActivePage(pageName);
			if (pageLoadToken !== this.pageLoadToken || this.selectedPage !== pageName) {
				return;
			}
			if (!page) {
				toast.error(__("Page not found"), {
					duration: Infinity,
				});
				return;
			}
			this.activePage = page;
			const blocks = JSON.parse(page.draft_blocks || page.blocks || "[]");
			if (switchingPage) {
				capture("builder_editor_opened", {
					page: page.name,
					block_count: countBlocks(blocks),
					is_published: Boolean(page.published),
				});
			}
			this.editPage(!resetCanvas);
			if (!Array.isArray(blocks)) {
				const canvasStore = useCanvasStore();
				canvasStore.pushBlocks([blocks]);
			}
			this.pageBlocks = [getBlockInstance(blocks[0] || getBlockTemplate("body"))];
			this.pageName = page.page_name as string;
			this.route = page.route || "/" + this.pageName.toLowerCase().replace(/ /g, "-");
			this.loadRouteVariables(page.name, routeParams);
			await this.setPageData(this.activePage);

			const canvasStore = useCanvasStore();
			// switching pages always exits any active version preview
			canvasStore.clearVersionPreview();
			canvasStore.activeCanvas?.setRootBlock(this.pageBlocks[0], resetCanvas, true, keepViewport);

			await this.loadPageClientScripts(page);

			nextTick(() => {
				const componentStore = useComponentStore();
				const interval = setInterval(() => {
					if (!componentStore.fetchingComponent.size) {
						this.settingPage = false;
						// the detached preview raises this tab by this name
						if (!editorDemo && router.currentRoute.value.name === "builder") window.name = `editor-${pageName}`;
						clearInterval(interval);
						// detect pinned component instances whose live component drifted
						componentStore.refreshComponentUpdates();
						// surface any warnings stashed by a just-completed snapshot restore
						const restoreWarnings = sessionStorage.getItem("builder:restoreWarnings");
						if (restoreWarnings) {
							sessionStorage.removeItem("builder:restoreWarnings");
							for (const message of JSON.parse(restoreWarnings) as string[]) {
								toast.warning(message);
							}
						}
					}
				}, 50);
			});
		},

		async loadPageClientScripts(page: BuilderPage) {
			if (!page.client_scripts?.length) {
				this.activePageScripts = [];
				return;
			}
			const scriptsResource = createListResource({
				doctype: "Builder Client Script",
				fields: ["script_type", "name", "script", "owner_page"],
				filters: [["name", "in", page.client_scripts.map((script) => script.builder_script)]],
				auto: true,
			});
			await scriptsResource.list.promise;
			this.activePageScripts = scriptsResource.data as BuilderClientScript[];
		},

		// An MCP client, Desk or another tab saved the page. A queued save of the old tree
		// is dropped, the same way as for Bob's server edits, so that it cannot write over
		// the newer draft. A save already in flight can still land after the outside write.
		async reloadIfChangedOutside() {
			const builderStore = useBuilderStore();
			const canvasStore = useCanvasStore();
			const pageName = this.activePage?.name;
			if (!pageName || canvasStore.editingMode !== "page" || canvasStore.versionPreviewBlock) return;
			if (builderStore.aiBuildingCanvas) return;
			while (this.saveId) await new Promise((resolve) => setTimeout(resolve, 100));
			const [page] = (await webPages.fetchOne.submit(pageName)) as BuilderPage[];
			if (page && page.modified !== this.activePage?.modified) await this.reloadOutsideChange(pageName);
		},

		async reloadOutsideChange(pageName: string) {
			const droppedEdit = this.savingPage;
			useBuilderStore().aiEditEpoch++;
			await this.setPage(pageName, false, router.currentRoute.value.query);
			this.scriptsVersion++;
			if (droppedEdit) {
				toast.warning(__("This page changed outside the editor"), {
					description: __("Your last edit was not saved."),
				});
			}
		},

		// a client script of this page was saved outside the client script manager
		async reloadPageClientScripts() {
			if (!this.activePage) return;
			const scriptText = () => this.activePageScripts.map((script) => script.name + script.script).join();
			const before = scriptText();
			await this.loadPageClientScripts(this.activePage);
			if (scriptText() !== before) this.scriptsVersion++;
		},

		loadRouteVariables(pageName: string, routeParams: Record<string, unknown> | null = null) {
			const stored = localStorage.getItem(`${pageName}:routeVariables`) || "{}";
			this.routeVariables = normalizeRouteVariables(JSON.parse(stored));
			if (routeParams) {
				Object.assign(this.routeVariables, normalizeRouteVariables(routeParams));
			}
		},

		async setActivePage(pageName: string) {
			this.selectedPage = pageName;
			const page = await this.fetchActivePage(pageName);
			if (!page) {
				return;
			}
			this.activePage = page;
		},

		async fetchActivePage(pageName?: string) {
			const webPageResource = await createDocumentResource({
				doctype: "Builder Page",
				name: pageName as string,
				auto: true,
			});
			try {
				await webPageResource.get.promise;
			} catch (e) {
				return null;
			}

			const page = webPageResource.doc as BuilderPage;
			return page;
		},

		editPage(retainSelection = false) {
			const canvasStore = useCanvasStore();
			if (!retainSelection) {
				canvasStore.activeCanvas?.clearSelection();
			}
			canvasStore.editingMode = "page";
		},

		async duplicatePage(page: BuilderPage) {
			toast.promise(
				createResource({
					url: "builder.api.duplicate_page",
					method: "POST",
					params: {
						page_name: page.name,
					},
				}).fetch(),
				{
					loading: __("Duplicating page"),
					success: async (page: BuilderPage) => {
						// load page and refresh
						router.push({ name: "builder", params: { pageId: page.page_name } }).then(() => {
							router.go(0);
						});
						return __("Page duplicated");
					},
				},
			);
		},
		deletePage: async (page: BuilderPage) => {
			const confirmed = await confirm(
				__("Are you sure you want to delete page: {0}?", [page.page_title || page.page_name]),
			);
			if (!confirmed) return false;
			const deletion = webPages.delete.submit(page.name);
			// toast.promise returns the toast id, not the promise
			toast.promise(deletion, {
				loading: __("Deleting page"),
				success: () => {
					return __("Page deleted");
				},
				error: () => {
					return __("Page deletion failed");
				},
			});
			await deletion;
			return true;
		},

		async publishPage(openInBrowser = true, staging = false) {
			await this.waitTillPageIsSaved();
			return webPages.runDocMethod
				.submit({
					name: this.selectedPage as string,
					method: staging ? "publish_to_staging" : "publish",
					route_variables: this.routeVariables,
				})
				.then(async () => {
					this.activePage = await this.fetchActivePage(this.selectedPage as string);
					this.snapshotsVersion++;
					if (!staging && !this.isHomePage(this.activePage)) {
						// the site's only live page becomes its home page when nothing else answers the site's root
						await builderSettings.reload();
						if (this.isHomePage(this.activePage)) {
							toast.success(__("This page is now your site's home page"));
						}
					}
					if (openInBrowser) {
						this.openPageInBrowser(this.activePage as BuilderPage);
					}
				});
		},

		async markAsStaging() {
			const pageName = this.selectedPage as string;
			const pageLoadToken = this.pageLoadToken;
			const confirmed = await confirm(
				__(
					'Mark "{0}" as staging? It stays reachable by its link, but search engines and the sitemap stop listing it.',
					[this.activePage?.page_title || __("this page")],
				),
			);
			if (!confirmed) {
				return;
			}
			await this.waitTillPageIsSaved();
			await webPages.runDocMethod.submit({ name: pageName, method: "mark_as_staging" });
			const page = await this.fetchActivePage(pageName);
			// another page may have opened meanwhile, and its canvas autosaves to activePage
			if (pageLoadToken === this.pageLoadToken && this.selectedPage === pageName) {
				this.activePage = page;
			}
			toast.success(__("Page marked as staging"));
			// marking the home page as staging clears it from Builder Settings
			builderSettings.reload();
		},

		async revertChanges() {
			const confirmed = await confirm(
				__(
					"This will revert all changes made to the page since the last publish. Are you sure you want to continue?",
				),
			);
			if (confirmed) {
				await this.updateActivePage("draft_blocks", null);
				this.setPage(this.activePage?.name as string);
			}
		},

		async createManualSnapshot(label?: string, pageName?: string) {
			const res = await webPages.runDocMethod.submit({
				name: pageName || (this.selectedPage as string),
				method: "create_manual_snapshot",
				label: label || null,
			});
			this.snapshotsVersion++;
			return res;
		},

		// a version's blocks carry its token values, so the preview shows its colors
		async previewVersion(snapshotName: string) {
			const res = await webPages.runDocMethod.submit({
				name: this.selectedPage as string,
				method: "get_version_preview",
				snapshot: snapshotName,
			});
			useCanvasStore().previewVersionBlocks(res?.message, snapshotName);
		},

		async getRestorePlan(snapshotName: string): Promise<RestoreChange[]> {
			const res = await webPages.runDocMethod.submit({
				name: this.selectedPage as string,
				method: "get_restore_plan",
				snapshot: snapshotName,
			});
			return res?.message || [];
		},

		async removePageOverrides() {
			await this.waitTillPageIsSaved();
			await webPages.runDocMethod.submit({
				name: this.selectedPage as string,
				method: "remove_page_overrides",
			});
			this.setPage(this.selectedPage as string, false);
			builderTokens.reload();
			toast.success(__("This page uses the current tokens and scripts"));
		},

		/** `live` puts an AI revert out as well, for an edit auto-publish put out. */
		async restoreSnapshot(snapshotName: string, shared: SharedRestore = "none", live = false) {
			// wait out any in-flight autosave so it can't clobber the restored draft
			await this.waitTillPageIsSaved();
			const res = await webPages.runDocMethod.submit({
				name: this.selectedPage as string,
				method: "restore_snapshot",
				snapshot: snapshotName,
				shared,
				...(live ? { live } : {}),
			});
			// surface any deleted-dependency warnings after the upcoming reload
			const warnings = (res?.message?.warnings || []) as string[];
			if (warnings.length) {
				sessionStorage.setItem("builder:restoreWarnings", JSON.stringify(warnings));
			}
			// router.go(0);
			// Instead of a hard reload, we could are just re-fetching the page document
			this.setPage(this.selectedPage as string, false);
			// a restore can add token copies or change shared tokens
			builderTokens.reload();
			// a restore auto-saves the draft it replaces, and a live page also gets a Publish version
			this.snapshotsVersion++;
			toast.success(__("Version restored"));
		},

		async unpublishPage(page?: BuilderPage) {
			const targetName = page?.name || this.selectedPage;
			const targetTitle = page?.page_title || page?.page_name || __("this page");
			const confirmed = await confirm(
				__('Are you sure you want to unpublish "{0}"? It will no longer be accessible on the website.', [
					targetTitle,
				]),
			);
			if (!confirmed) {
				return;
			}
			return webPages.setValue
				.submit({
					name: targetName,
					published: false,
					staging: false,
				})
				.then(() => {
					toast.success(__("Page unpublished"));
					if (page) {
						page.published = 0;
						page.staging = 0;
					} else {
						this.setPage(this.selectedPage as string);
					}
					builderSettings.reload();
				});
		},

		updateActivePage(key: keyof BuilderPage, value: any) {
			if (!this.activePage) {
				return;
			}
			// Optimistically update in-place so reactive bindings stay consistent
			this.activePage[key] = value;
			return webPages.setValue.submit({
				name: this.activePage.name as string,
				[key]: value,
			});
		},

		savePage() {
			const builderStore = useBuilderStore();
			if (builderStore.readOnlyMode || builderStore.aiBuildingCanvas) {
				// callers may have optimistically set this before invoking savePage
				this.savingPage = false;
				return;
			}

			// Own the flag here (not only in the editor watch) so every caller —
			// including direct savePage() calls — keeps waitTillPageIsSaved reliable.
			this.savingPage = true;

			const canvasStore = useCanvasStore();
			const pageData = JSON.stringify(
				canvasStore
					.getPageBlocks()
					.filter((block): block is Block => block !== undefined)
					.map((block: Block) => getCopyWithoutParent(block)),
			);
			const saveId = generateId();

			// more save requests can be triggered till the first one is completed
			this.saveId = saveId;
			const args = {
				name: this.activePage?.name || this.selectedPage,
				draft_blocks: pageData,
			};
			return webPages.setValue
				.submit(args)
				.then((page: BuilderPage) => {
					if (this.activePage) {
						Object.assign(this.activePage, page);
					} else {
						this.activePage = page;
					}
				})
				.catch((e: { exc_type?: string }) => {
					if (e?.exc_type === "InReadOnlyMode") {
						builderStore.isSiteInReadOnlyMode = true;
						return;
					}
					throw e;
				})
				.finally(() => {
					if (this.saveId === saveId) {
						this.saveId = null;
						this.savingPage = false;
					}
					canvasStore.activeCanvas?.toggleDirty(false);
				});
		},

		setPageData(page?: BuilderPage) {
			// apps can feed data through the builder_page_data hook, so a page without a script can still have data
			if (!page) {
				this.pageData = {};
				return;
			}
			return webPages.runDocMethod
				.submit({
					method: "get_page_data",
					name: page.name,
					route_variables: this.routeVariables,
				})
				.then((data: { message: { [key: string]: [] } }) => {
					this.pageData = data.message;
				})
				.catch((error: unknown) => {
					// the server's message names the script's error and line; a traceback is not always sent
					toast.error(__("There was an error while fetching page data"), {
						description: getErrorMessage(error),
					});
				});
		},

		/** Persist a generated page_data_script (the static-repeater data shim) and
		 * refresh pageData so repeaters render immediately in the editor. The script
		 * is code we generate from the AI's JSON data — never AI-authored. */
		applyRepeaterDataScript(script: string) {
			const name = this.activePage?.name || this.selectedPage;
			if (!name) return;
			if (this.activePage) this.activePage.page_data_script = script;
			return webPages.setValue
				.submit({ name, page_data_script: script })
				.then((page: BuilderPage) => {
					this.activePage = page;
					this.setPageData(page);
				})
				.catch(() => null);
		},

		setRouteVariable(variable: string, value: string) {
			this.routeVariables[variable] = value;
			localStorage.setItem(`${this.selectedPage}:routeVariables`, JSON.stringify(this.routeVariables));
			this.setPageData(this.activePage as BuilderPage);
		},

		detachPreview(pageId: string) {
			const previewURL = router.resolve({
				name: "preview",
				params: { pageId },
			}).href;
			// one name per page, so an editor does not take over another editor's detached tab
			const tabName = `${DETACHED_PREVIEW_TAB}-${pageId}`;
			// one detached tab per editor: send the open one to this page
			let tab = this.detachedPreview?.tab.closed ? null : (this.detachedPreview?.tab ?? null);
			try {
				if (tab) {
					tab.name = tabName;
					tab.location.assign(previewURL);
				}
			} catch (error) {
				// a tab that went to another origin blocks these, so open a new one
				if (!(error instanceof DOMException && error.name === "SecurityError")) throw error;
				tab = null;
			}
			tab ??= window.open(previewURL, tabName);
			// raw: a Vue proxy of a Window throws after the tab goes cross-origin
			if (tab) this.detachedPreview = markRaw({ tab, pageId });
			tab?.focus();
			return tab;
		},

		findDetachedPreview() {
			window.addEventListener("message", (event) => {
				if (event.origin !== window.location.origin || !event.data?.detachedPreviewOf) return;
				this.detachedPreview = markRaw({ tab: event.source as Window, pageId: event.data.detachedPreviewOf });
			});
			const channel = new BroadcastChannel(DETACHED_PREVIEW_CHANNEL);
			channel.postMessage("find");
			channel.close();
		},

		announceDetachedPreview(pageId: string) {
			this.getEditorTab()?.postMessage({ detachedPreviewOf: pageId }, window.location.origin);
		},

		getDetachedPreview(pageId: string) {
			if (this.detachedPreview?.tab.closed) this.detachedPreview = null;
			if (this.detachedPreview?.pageId !== pageId) return null;
			return this.detachedPreview.tab;
		},

		getEditorTab() {
			const opener = window.opener as Window | null;
			return opener && !opener.closed ? opener : null;
		},

		// Chrome ignores focus() on another tab, so raise it by name with no URL to reload
		focusEditorTab() {
			const editorTab = this.getEditorTab();
			if (!editorTab) return false;
			if (editorTab.name) window.open("", editorTab.name);
			editorTab.focus();
			return true;
		},

		openPreview(pageId: string) {
			const tab = this.getDetachedPreview(pageId);
			if (tab) tab.focus();
			// getDetachedPreview drops a closed tab, so this one shows another page
			else if (this.detachedPreview) this.detachPreview(pageId);
			else router.push({ name: "preview", params: { pageId } });
		},

		openPageInBrowser(page: BuilderPage) {
			// the hosting app serves what visitors see somewhere else than at the page's route
			if (fp.view_live_url) return void window.open(fp.view_live_url, "builder-preview");
			const pageURL = this.getResolvedPageURL(true, page);
			// a tab on the live host is cross-origin, so opening it again is the only reload there is
			if (isMounted) return void window.open(liveOrigin() + pageURL, "builder-preview");
			const targetWindow = window.open(pageURL, "builder-preview");
			if (targetWindow?.location.pathname === pageURL) {
				targetWindow?.location.reload();
			} else {
				setTimeout(() => {
					// wait for the page to load
					targetWindow?.location.reload();
				}, 50);
			}
		},

		getResolvedPageURL(prependSlash = true, page: BuilderPage | null = null) {
			let route = page?.route || this.activePage?.route || "/";
			if (this.pageData) {
				const routeVariables = getRouteVariables(route || "");
				routeVariables.forEach((variable: string) => {
					const routeVariableValue = this.routeVariables[variable];
					if (routeVariableValue) {
						if (route?.includes(`<${variable}>`)) {
							route = route?.replace(`<${variable}>`, routeVariableValue);
						} else if (route?.includes(`:${variable}`)) {
							route = route?.replace(`:${variable}`, routeVariableValue);
						}
					}
				});
			}
			return `${prependSlash ? "/" : ""}${route}`;
		},

		async waitTillPageIsSaved() {
			// small delay so that all the save requests are triggered
			if (!this.savingPage) {
				await new Promise((resolve) => setTimeout(resolve, 300));
			}
			return new Promise((resolve) => {
				const interval = setInterval(() => {
					if (!this.savingPage) {
						clearInterval(interval);
						resolve(null);
					}
				}, 100);
			});
		},
		isHomePage(page: BuilderPage | null = null) {
			return builderSettings.doc?.home_page === (page || this.activePage)?.route;
		},
	},
});

export default usePageStore;
