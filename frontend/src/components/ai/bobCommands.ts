import { chatsLevel } from "@/components/ai/commands/chats";
import { effortLevel } from "@/components/ai/commands/effort";
import { modelLevel } from "@/components/ai/commands/models";
import { providersLevel } from "@/components/ai/commands/providers";
import { publishLevel } from "@/components/ai/commands/publishing";
import type { BobContext } from "@/components/ai/commands/shared";
import { slashCommands, type SlashCommand } from "@/components/ai/slashCommands";

/** Bob's built-in "/" commands. Returns the unregister for when the chat panel unmounts. */
export function registerBobCommands(ctx: BobContext): () => void {
	const commands: SlashCommand[] = [
		{
			name: "model",
			description: "Switch model",
			icon: "lucide-cpu",
			submenu: true,
			run: (arg) => modelLevel(ctx, arg),
		},
		{
			name: "effort",
			aliases: ["thinking", "think"],
			description: "How hard Bob thinks",
			icon: "lucide-brain",
			submenu: true,
			run: () => effortLevel(ctx),
		},
		{
			name: "autopublish",
			aliases: ["publishing"],
			description: "Publish Bob's edits by themselves",
			icon: "lucide-cloud-upload",
			submenu: true,
			run: () => publishLevel(),
		},
		{
			name: "providers",
			submenu: true,
			aliases: ["credits", "connect", "setup"],
			description: "Connect providers, see credits",
			icon: "lucide-server",
			run: () => providersLevel(ctx),
		},
		{
			name: "chats",
			submenu: true,
			aliases: ["history", "resume"],
			description: "Your chats",
			icon: "lucide-history",
			run: () => chatsLevel(ctx),
		},
		{
			name: "plugin",
			aliases: ["tool", "extend"],
			description: "Build a tool for this editor",
			icon: "lucide-plug",
			run: (arg) => {
				const build = async (idea: string): Promise<void> => {
					const accepted = await ctx.chat.selectOption(`Build an editor plugin: ${idea.trim()}`, `/plugin ${idea.trim()}`);
					if (!accepted) throw new Error("Bob couldn't start the plugin request. Please try again.");
				};
				if (arg.trim()) return build(arg);
				return {
					title: "New editor plugin",
					note: "Only you get it, until you share it.",
					input: { placeholder: "What should it do? e.g. list images without alt text", submit: build },
				};
			},
		},
		{
			name: "new",
			aliases: ["clear"],
			description: "New chat",
			icon: "lucide-plus",
			run: () => ctx.chat.newSession(),
		},
	];
	const unregisters = commands.map((command) => slashCommands.register(command));
	return () => unregisters.forEach((unregister) => unregister());
}
