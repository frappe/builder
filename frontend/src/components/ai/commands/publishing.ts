import type { MenuItem, MenuLevel } from "@/components/ai/commandMenu";
import useBuilderStore from "@/stores/builderStore";

const CHOICES = [
	{ on: false, key: "draft", label: "Keep as draft", description: "You publish when you're ready" },
	{ on: true, key: "auto", label: "Publish automatically", description: "Each finished edit goes live by itself" },
];

/** What happens to the page when Bob finishes an edit: the user's own choice, kept on the server. */
export function publishLevel(): MenuLevel {
	const builderStore = useBuilderStore();
	return {
		title: "When Bob finishes an edit",
		note: "A page on staging stays on staging. Revert takes the live page back too.",
		items: () =>
			CHOICES.map(
				(choice): MenuItem => ({
					key: choice.key,
					label: choice.label,
					description: choice.description,
					selected: choice.on === builderStore.aiAutoPublish,
					run: () => builderStore.setAIAutoPublish(choice.on),
				}),
			),
	};
}
