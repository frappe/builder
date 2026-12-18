import useBuilderStore from "@/stores/builderStore";
import { getErrorMessage } from "@/utils/helpers";
import { toast } from "frappe-ui";

/** Flip whether Bob's finished edits publish themselves: the user's own choice, kept on the server. */
export async function toggleAutoPublish(): Promise<void> {
	const builderStore = useBuilderStore();
	const on = !builderStore.aiAutoPublish;
	try {
		await builderStore.setAIAutoPublish(on);
	} catch (error) {
		toast.error(getErrorMessage(error, "Couldn't change auto-publish"));
		return;
	}
	toast.success(on ? "Bob's edits now go live by themselves" : "Bob's edits now wait for you to publish");
}
