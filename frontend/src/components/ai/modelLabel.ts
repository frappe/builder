import type { AIProvider } from "@/components/ai/types";

/** Each model's name as the composer and model menu show it, by model. A maker's name that two or more of a
 * provider's models start with ("Claude" in Claude Opus 5.6 and Claude Sonnet 5.6) is dropped from those models.
 * A first word that carries the version ("GPT-6.1" in GPT-6.1 Sol and GPT-6.1 Terra) stays, and so does one
 * followed by a version ("Gemini" in Gemini 3.8 Flash): "Terra" or "3.8 Flash" alone would name no model. */
export function shortModelLabels(groups: AIProvider[]): Map<string, string> {
	const labels = new Map<string, string>();
	for (const { models } of groups) {
		const shared = sharedMakers(models.map((m) => m.label));
		for (const model of models) {
			const maker = makerWord(model.label);
			labels.set(
				model.name,
				maker && shared.has(maker) ? model.label.trim().slice(maker.length).trimStart() : model.label,
			);
		}
	}
	return labels;
}

/** The lab a model comes from, by its name: "claude" for Claude Opus 5.6, "gpt" for GPT-6.1 Sol. */
export function modelLab(label: string): string {
	return label.trim().split(/[\s-]/)[0].toLowerCase();
}

/** Makers' names that two or more labels start with. */
function sharedMakers(labels: string[]): Set<string> {
	const counts = new Map<string, number>();
	for (const maker of labels.map(makerWord).filter(Boolean)) counts.set(maker, (counts.get(maker) ?? 0) + 1);
	return new Set([...counts].filter(([, n]) => n > 1).map(([maker]) => maker));
}

/** The label's first word when it is a maker's name before a model's ("Claude" Opus 5.6), else "". */
function makerWord(label: string): string {
	const words = label.trim().split(/\s+/);
	return words.length > 1 && !/\d/.test(words[0]) && !/^\d/.test(words[1]) ? words[0] : "";
}
