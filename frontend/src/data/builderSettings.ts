import "@/setupFrappeUIResource";
import builderProjectFolder from "@/data/builderProjectFolder";
import { createDocumentResource } from "frappe-ui";

const builderSettings = createDocumentResource({
	doctype: "Builder Settings",
	name: "Builder Settings",
});

// the settings panes read the folders too, so a surface waits for both before it shows a pane
async function loadSettings() {
	await Promise.all([
		builderSettings.doc || builderSettings.reload(),
		builderProjectFolder.data || builderProjectFolder.fetch(),
	]);
}

export { builderSettings, loadSettings };
