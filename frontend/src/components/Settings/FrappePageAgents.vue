<template>
	<div class="flex flex-col gap-5">
		<p class="text-p-sm text-ink-gray-6">
			{{
				__(
					"Connect an AI app to your account, then ask it to build, edit and publish pages. It can also create sites and manage their members and domains.",
				)
			}}
		</p>
		<Select v-model="selected" class="w-48" :label="__('Connect from')" :options="apps" />
		<div class="flex items-center gap-2">
			<div
				class="flex min-h-8 min-w-0 flex-1 items-center gap-2 rounded-4 bg-surface-gray-2 py-0.5 pl-2.5 pr-0.5">
				<code class="min-w-0 flex-1 break-words font-mono text-p-xs text-ink-gray-9">{{ app.text }}</code>
				<Button
					variant="ghost"
					icon="lucide-copy"
					:aria-label="__('Copy')"
					:tooltip="__('Copy')"
					@click="copy(app.text)" />
			</div>
			<Button
				v-if="app.link"
				variant="solid"
				size="md"
				icon-right="lucide-arrow-up-right"
				:label="app.link.label"
				:href="app.link.url" />
		</div>
		<ol class="flex list-decimal flex-col gap-1.5 pl-4 text-p-sm text-ink-gray-7">
			<li v-for="step in app.steps" :key="step" class="pl-1">{{ step }}</li>
		</ol>
		<p class="border-t border-outline-gray-1 pt-4 text-p-sm text-ink-gray-5">
			{{
				__(
					"The app works as you, on every site you are a member of, with your role on each. Its changes are saved right away, so check what it is about to do before you approve it.",
				)
			}}
		</p>
	</div>
</template>
<script setup lang="ts">
// frappe.page's AI Agents pane: one MCP server on the app host serves all of an account's sites.
import { __ } from "@/translation";
import { fp } from "@/utils/frappePage";
import { Button, Select, toast } from "frappe-ui";
import { computed, ref } from "vue";

type App = {
	value: string;
	label: string;
	/** the address or command to copy */
	text: string;
	steps: string[];
	link?: { label: string; url: string };
};

const address = fp.mcp_url ?? "";
// opens Claude's "Add custom connector" form filled in: claude.com/docs/connectors/building/directory-vs-custom
const claudeInstallURL = `https://claude.ai/customize/connectors?${new URLSearchParams({
	modal: "add-custom-connector",
	connectorName: address && new URL(address).hostname,
	connectorUrl: address,
})}`;

const apps: App[] = [
	{
		value: "claude",
		label: __("Claude"),
		text: address,
		link: { label: __("Add to Claude"), url: claudeInstallURL },
		steps: [
			__("Click Add to Claude. The name and address are already filled in."),
			__("Add the connector, then click Connect and sign in."),
		],
	},
	{
		value: "chatgpt",
		label: __("ChatGPT"),
		text: address,
		link: { label: __("Open ChatGPT"), url: "https://chatgpt.com/plugins" },
		steps: [
			__("Copy the address, then open ChatGPT's Plugins page."),
			__("Click Add, then Add custom MCP server."),
			__("Enter a name and paste the address under Connection. Leave Authentication on OAuth."),
			__("Tick I understand and want to continue, click Create as a plugin, then sign in."),
		],
	},
	{
		value: "claude_code",
		label: __("Claude Code"),
		text: `claude mcp add --transport http frappe-page ${address}`,
		steps: [
			__("Run this command in your terminal."),
			__("Type /mcp in Claude Code, choose frappe-page and sign in."),
		],
	},
	{
		value: "codex",
		label: __("Codex"),
		text: `codex mcp add frappe-page --url ${address}`,
		steps: [
			__("Run this command in your terminal."),
			__("Sign in when your browser opens. If it does not open, run codex mcp login frappe-page."),
		],
	},
	{
		value: "other",
		label: __("Other"),
		text: address,
		steps: [
			__("Add this address to your app as a remote MCP server."),
			__("Sign in when it asks. The app must support OAuth."),
		],
	},
];

const selected = ref("claude");
const app = computed(() => apps.find(({ value }) => value === selected.value) ?? apps[0]);

const copy = async (text: string) => {
	try {
		await navigator.clipboard.writeText(text);
		toast.success(__("Copied to clipboard"));
	} catch {
		toast.error(__("Failed to copy"));
	}
};
</script>
