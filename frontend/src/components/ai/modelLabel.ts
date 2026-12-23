import type { AIProvider } from "@/components/ai/types";

/** Each model's name as the composer and model menu show it, by model. The provider heads its group, so a
 * first word that two or more of its models share (Anthropic's all start "Claude") is dropped from those
 * models. A group can mix labs (the Frappe provider serves Claude and GPT), so the rest keep their names. */
export function shortModelLabels(groups: AIProvider[]): Map<string, string> {
	const labels = new Map<string, string>();
	for (const { models } of groups) {
		const shared = sharedFirstWords(models.map((m) => m.label));
		for (const model of models) {
			const first = firstWord(model.label);
			labels.set(
				model.name,
				shared.has(first) ? model.label.trim().slice(first.length).trimStart() : model.label,
			);
		}
	}
	return labels;
}

/** First words that two or more labels start with, each of them followed by more words. */
function sharedFirstWords(labels: string[]): Set<string> {
	const counts = new Map<string, number>();
	for (const label of labels) {
		const words = label.trim().split(/\s+/);
		if (words.length > 1) counts.set(words[0], (counts.get(words[0]) ?? 0) + 1);
	}
	return new Set([...counts].filter(([, n]) => n > 1).map(([word]) => word));
}

function firstWord(label: string): string {
	const words = label.trim().split(/\s+/);
	return words.length > 1 ? words[0] : "";
}
