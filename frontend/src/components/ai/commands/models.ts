import type { MenuItem, MenuLevel } from "@/components/ai/commandMenu";
import { addModelItem } from "@/components/ai/commands/addModel";
import { effortLabel, effortLevel } from "@/components/ai/commands/effort";
import { api, creditsLabel, withCredits, type BobContext } from "@/components/ai/commands/shared";
import { formatRate } from "@/components/ai/credits";
import { modelLab } from "@/components/ai/modelLabel";
import type { AIModel, AIProvider } from "@/components/ai/types";

export function modelLevel(ctx: BobContext, query = ""): MenuLevel {
	return {
		title: "Model",
		query,
		empty: "No models yet. Connect one with /providers.",
		items: withCredits(
			ctx,
			() => loadGroups(ctx),
			(groups) => groups.filter((g) => g.models.some((m) => m.gateway)).map((g) => g.provider),
			(groups, credits) => [
				// the effort goes with the model: the composer shows them as one, "Opus 5.5 High"
				{
					key: "effort",
					label: "Thinking effort",
					description: effortLabel(ctx.chat.selectedEffort.value),
					icon: "lucide-brain",
					submenu: true,
					pinned: true,
					run: () => effortLevel(ctx),
				},
				...groups.flatMap((group) => {
					// a lone provider needs no name over its models, unless it has a balance to show
					const balance = creditsLabel(credits[group.provider]);
					const heading =
						groups.length > 1 || balance ? [group.provider, balance].filter(Boolean).join(" · ") : undefined;
					return byLab(group.models).map((model): MenuItem => ({
						key: model.name,
						label: ctx.chat.modelLabels.value.get(model.name) ?? model.label,
						description: model.ready === false ? "No API key" : undefined,
						// what it costs in the site's credits, next to Opus 5.5
						hint: formatRate(model.credit_rate),
						group: heading,
						section: `${group.provider}:${modelLab(model.label)}`,
						selected: model.name === ctx.chat.selectedModel.value,
						run: () => {
							ctx.chat.selectedModel.value = model.name;
						},
					}));
				}),
				// the site's own provider already offers every model its host serves: nothing to add there
				...(groups.some((g) => !isIncluded(g))
					? [
							addModelItem(
								ctx,
								groups.filter((g) => !isIncluded(g)).map((g) => g.provider),
							),
						]
					: []),
			],
		),
	};
}

/** A provider's models with each lab's together, the labs in the order the provider lists them, each lab's
 * cheapest first when every one of them has a credit rate. */
function byLab(models: AIModel[]): AIModel[] {
	const labs = new Map<string, AIModel[]>();
	for (const model of models) {
		const lab = modelLab(model.label);
		labs.set(lab, [...(labs.get(lab) ?? []), model]);
	}
	return [...labs.values()].flatMap((lab) =>
		lab.every((m) => typeof m.credit_rate === "number")
			? [...lab].sort((a, b) => (a.credit_rate as number) - (b.credit_rate as number))
			: lab,
	);
}

function isIncluded(group: AIProvider): boolean {
	return group.models.some((m) => m.from_site_config);
}

/** The picker's providers, fetched fresh: a gateway adds and retires models without notice. */
async function loadGroups(ctx: BobContext): Promise<AIProvider[]> {
	const groups = (await api<AIProvider[]>("builder.ai.api.get_ai_models")) || [];
	ctx.chat.availableModels.value = groups;
	return groups;
}
