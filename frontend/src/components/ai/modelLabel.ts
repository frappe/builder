import type { AIProvider } from "@/components/ai/types";

/** Each model's name as the composer and model menu show it, by model. The provider heads its group, so a
 * first word every model of a provider shares (all of Anthropic's start "Claude") is dropped. */
export function shortModelLabels(groups: AIProvider[]): Map<string, string> {
	const labels = new Map<string, string>();
	for (const { models } of groups) {
		const shared = sharedFirstWord(models.map((m) => m.label));
		for (const model of models) {
			labels.set(model.name, shared ? model.label.trim().slice(shared.length).trimStart() : model.label);
		}
	}
	return labels;
}

/** The first word of every label, when there are two or more and each has more words after it. */
function sharedFirstWord(labels: string[]): string {
	const words = labels.map((label) => label.trim().split(/\s+/));
	const first = words[0]?.[0] ?? "";
	return labels.length > 1 && words.every((w) => w.length > 1 && w[0] === first) ? first : "";
}
