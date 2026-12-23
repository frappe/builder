import type { MenuItem, MenuLevel } from "@/components/ai/commandMenu";
import { addModelItem } from "@/components/ai/commands/addModel";
import { effortLabel, effortLevel } from "@/components/ai/commands/effort";
import { api, creditsLabel, withCredits, type BobContext } from "@/components/ai/commands/shared";
import { formatRate } from "@/components/ai/credits";
import type { AIProvider } from "@/components/ai/types";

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
				...groups.flatMap((group) =>
					group.models.map((model): MenuItem => ({
						key: model.name,
						label: ctx.chat.modelLabels.value.get(model.name) ?? model.label,
						description: model.ready === false ? "No API key" : undefined,
						// what it costs in the site's credits, next to Opus 5.5
						hint: formatRate(model.credit_rate),
						group: [group.provider, creditsLabel(credits[group.provider])].filter(Boolean).join(" · "),
						selected: model.name === ctx.chat.selectedModel.value,
						run: () => {
							ctx.chat.selectedModel.value = model.name;
						},
					})),
				),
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

function isIncluded(group: AIProvider): boolean {
	return group.models.some((m) => m.from_site_config);
}

/** The picker's providers, fetched fresh: a gateway adds and retires models without notice. */
async function loadGroups(ctx: BobContext): Promise<AIProvider[]> {
	const groups = (await api<AIProvider[]>("builder.ai.api.get_ai_models")) || [];
	ctx.chat.availableModels.value = groups;
	return groups;
}
