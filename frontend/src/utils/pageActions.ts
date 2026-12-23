import { markNewPage } from "@/components/ai/newPage";
import builderProjectFolder from "@/data/builderProjectFolder";
import router from "@/router";
import useBuilderStore from "@/stores/builderStore";
import usePageStore from "@/stores/pageStore";
import { __ } from "@/translation";
import { BuilderPage, BuilderProjectFolder } from "@/types/doctypes";
import { webPages } from "@/data/webPage";
import { getRootBlockTemplate } from "@/utils/helpers";
import { createListResource, createResource, dialog } from "frappe-ui";
import { ref } from "vue";

export const FOLDER_PAGE_LIMIT = 500;

// the pages of one folder, the one the open page lives in; PagesSection points it at that folder
export const folderPages = createListResource({
	method: "GET",
	doctype: "Builder Page",
	fields: ["name", "page_name", "page_title", "route", "project_folder", "published", "staging", "is_standard"],
	filters: { is_template: 0, project_folder: "" },
	// creation order keeps a template's pages in the order the template lists them
	orderBy: "creation asc",
	pageLength: FOLDER_PAGE_LIMIT,
});

// bumped after any page change so every page list refreshes from the server
export const pagesVersion = ref(0);

export function notifyPagesChanged() {
	pagesVersion.value++;
	webPages.reload();
}

const isOpen = (page: BuilderPage) => page.name === usePageStore().activePage?.name;

export async function openPage(page: BuilderPage) {
	if (isOpen(page)) return;
	const pageStore = usePageStore();
	// a page switch mid-debounce would save the old edits onto whichever page is loaded by then
	if (pageStore.savingPage) await pageStore.waitTillPageIsSaved();
	router.push({ name: "builder", params: { pageId: page.name } });
}

// template titles repeat the site name ("Rooms · Tide House"), the folder already says it
export const shortTitle = (page: BuilderPage) =>
	(page.page_title || page.page_name || "").split(/\s+[·|—]\s+/)[0];

export function createPageIn(folder: string) {
	router.push({ name: "builder", params: { pageId: "new" }, query: folder ? { folder } : {} });
}

/**
 * `folder` while it exists, else no folder: the remembered one may have been deleted since, and a page
 * can't be saved into a folder that isn't there. A folder that is gone also stops being the selected one.
 */
export async function existingFolder(folder: string | null | undefined): Promise<string> {
	if (!folder) return "";
	const count = await createResource({ url: "frappe.client.get_count" }).submit({
		doctype: "Builder Project Folder",
		filters: { name: folder },
	});
	if (count) return folder;
	const builderStore = useBuilderStore();
	if (builderStore.activeFolder === folder) builderStore.activeFolder = "";
	return "";
}

/** A new empty page, saved: what opening "new" makes, for a caller that needs the page's name first. */
export async function insertBlankPage(folder = useBuilderStore().activeFolder): Promise<BuilderPage> {
	const page = { page_title: "My Page", draft_blocks: [getRootBlockTemplate()] } as BuilderPage;
	const projectFolder = await existingFolder(folder);
	if (projectFolder) page.project_folder = projectFolder;
	const inserted: BuilderPage = await webPages.insert.submit(page);
	markNewPage(inserted.name);
	return inserted;
}

// the open page saves through the page store so its unsaved state stays consistent
async function setPageValue(page: BuilderPage, field: keyof BuilderPage, value: string) {
	if (isOpen(page)) {
		// the list refreshes below, so wait for the save or it comes back with the old value
		await usePageStore().updateActivePage(field, value);
	} else {
		await createResource({ url: "frappe.client.set_value" }).submit({
			doctype: "Builder Page",
			name: page.name,
			fieldname: field,
			value,
		});
	}
	notifyPagesChanged();
}

const movePage = (page: BuilderPage, folder: string) => {
	if ((page.project_folder || "") !== folder) setPageValue(page, "project_folder", folder);
};

function renamePage(page: BuilderPage) {
	dialog.prompt({
		title: __("Rename Page"),
		size: "sm",
		confirmLabel: __("Rename"),
		fields: [{ name: "title", label: __("Title"), required: true, defaultValue: page.page_title || "" }],
		onConfirm: ({ values }) => setPageValue(page, "page_title", values.title),
	});
}

function firstPageIn(folder: string, extraFilters = {}): Promise<BuilderPage[]> {
	return createResource({ url: "frappe.client.get_list" }).submit({
		doctype: "Builder Page",
		fields: ["name"],
		filters: { is_template: 0, project_folder: folder, ...extraFilters },
		order_by: "creation asc",
		limit_page_length: 1,
	});
}

// the page after it in its folder's loaded list, else the one before
function loadedNeighbour(page: BuilderPage) {
	const siblings = (folderPages.data ?? []).filter((row: BuilderPage) => row.project_folder === page.project_folder);
	const index = siblings.findIndex((row: BuilderPage) => row.name === page.name);
	if (index === -1) return;
	return siblings[index + 1] ?? siblings[index - 1];
}

export async function deletePage(page: BuilderPage) {
	const wasOpen = isOpen(page);
	const neighbour = wasOpen ? loadedNeighbour(page) : undefined;
	if (!(await usePageStore().deletePage(page))) return;
	notifyPagesChanged();
	if (!wasOpen) return;
	// a search or the row limit can leave the loaded list without the folder's other pages
	const next = neighbour ?? (page.project_folder ? (await firstPageIn(page.project_folder))[0] : undefined);
	router.push(next ? { name: "builder", params: { pageId: next.name } } : { name: "home" });
}

// protected pages and a read-only editor must not be renamed, moved or deleted from here
function isLocked(page: BuilderPage) {
	return (Boolean(page.is_standard) && !window.is_developer_mode) || (isOpen(page) && useBuilderStore().readOnlyMode);
}

const folderNames = (): string[] =>
	(builderProjectFolder.data ?? [])
		.map((folder: BuilderProjectFolder) => folder.folder_name)
		.filter((name) => name !== undefined);

export function pageMenu(page: BuilderPage) {
	const pageStore = usePageStore();
	const moveTargets = [
		{
			label: __("New folder…"),
			icon: "lucide-folder-plus",
			onClick: () => promptNewFolder((folder) => movePage(page, folder)),
		},
		...folderNames().map((name) => ({ label: name, icon: "lucide-folder", onClick: () => movePage(page, name) })),
		{ label: __("No folder"), icon: "lucide-folder-x", onClick: () => movePage(page, "") },
	].filter((target) => target.label !== (page.project_folder || __("No folder")));
	return [
		{
			group: __("Page"),
			hideLabel: true,
			options: [
				{
					label: __("Rename"),
					icon: "lucide-pencil",
					condition: () => !isLocked(page),
					onClick: () => renamePage(page),
				},
				{ label: __("Duplicate"), icon: "lucide-copy", onClick: () => pageStore.duplicatePage(page) },
				{
					label: __("Move to"),
					icon: "lucide-folder-input",
					condition: () => !isLocked(page),
					submenu: moveTargets,
				},
				{
					label: __("View Live Page"),
					icon: "lucide-globe",
					condition: () => Boolean(page.published || page.staging),
					onClick: () => pageStore.openPageInBrowser(page),
				},
			],
		},
		{
			group: __("Danger"),
			hideLabel: true,
			options: [
				{
					label: __("Delete"),
					icon: "lucide-trash",
					theme: "red" as const,
					condition: () => !page.is_standard && !isLocked(page),
					onClick: () => deletePage(page),
				},
			],
		},
	];
}

// onCreate lets a flow like "Move to > New folder" continue with the new folder
function promptNewFolder(onCreate?: (folder: string) => void) {
	dialog.prompt({
		title: __("New Folder"),
		size: "sm",
		confirmLabel: __("Create"),
		fields: [{ name: "folder_name", label: __("Folder Name"), required: true }],
		onConfirm: async ({ values }) => {
			await builderProjectFolder.insert.submit({ folder_name: values.folder_name });
			onCreate?.(values.folder_name);
		},
	});
}
