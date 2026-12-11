import type { MenuStep } from "@/components/ai/commandMenu";
import { createRegistry, type RegistryItem } from "@/utils/createRegistry";

export type SlashCommand = RegistryItem & {
	description: string;
	icon: string;
	aliases?: string[];
	/** opens a level of its own, so its row shows a chevron */
	submenu?: boolean;
	/** `arg` is whatever follows the command, e.g. "glm" in "/model glm" */
	run: (arg: string) => MenuStep | Promise<MenuStep>;
};

/** Bob's "/" commands. Built-ins and plugins register through the same call. */
export const slashCommands = createRegistry<SlashCommand>();

export function commandToken(text: string): string {
	const token = /^\/[\w-]+(?=\s|$)/.exec(text)?.[0];
	if (!token) return "";
	const name = token.slice(1).toLowerCase();
	return slashCommands.visible.value.some((command) => command.name === name || command.aliases?.includes(name))
		? token
		: "";
}
