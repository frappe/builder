import router from "@/router";

/**
 * The page the user just made. Bob opens it on a blank chat, not on their last chat, which waits in
 * the switcher. This lasts until the user goes to another page: from then on, as everywhere, the chat
 * they have goes on with them.
 */
let newPage = "";

/** The user made this page and is about to open it. */
export function markNewPage(page: string) {
	newPage = page;
}

export function isNewPage(page: string) {
	return !!page && page === newPage;
}

router.afterEach((to) => {
	const page = to.name === "builder" ? String(to.params.pageId) : "";
	// "new" is the editor's step before the page exists
	if (page !== "new" && page !== newPage) newPage = "";
});
