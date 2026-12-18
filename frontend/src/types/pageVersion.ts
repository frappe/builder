// What a restore does to the shared documents a version pins (see BuilderPage.restore_snapshot)
export type SharedRestore = "none" | "all_pages" | "this_page";

// A shared document the page uses whose live state differs from the version (see get_restore_plan)
export interface RestoreChange {
	type: "token" | "script";
	name: string;
	label: string;
	// null when the document was deleted after the version
	live: unknown;
	version: unknown;
	other_pages: number;
}
