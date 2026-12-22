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
		<div class="flex flex-col gap-2">
			<p class="text-p-sm text-ink-gray-6">
				<template v-if="app.page">
					{{ __("Go to") }}
					<a class="text-ink-gray-9 underline" target="_blank" :href="`https://${app.page}`">
						{{ app.page }}
					</a>
				</template>
				{{ app.steps }}
			</p>
			<div class="flex items-center gap-2 rounded-4 bg-surface-gray-1 px-3 py-2">
				<code class="min-w-0 flex-1 break-words font-mono text-p-xs text-ink-gray-9">{{ app.text }}</code>
				<Button variant="subtle" icon-left="lucide-copy" :label="__('Copy')" @click="copy(app.text)" />
			</div>
		</div>
		<p class="text-p-sm text-ink-gray-6">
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

const address = fp.mcp_url ?? "";

const apps = [
	{
		value: "claude",
		label: __("Claude"),
		steps: __(
			"and click Add, then Add custom connector, and enter this address. Then click Connect and sign in. On a Team or Enterprise plan, an owner adds it first.",
		),
		page: "claude.ai/customize/connectors",
		text: address,
	},
	{
		value: "chatgpt",
		label: __("ChatGPT"),
		steps: __(
			"and click the plus button, then Add custom MCP server, and enter this address with OAuth sign-in. This needs a Business, Enterprise or Edu plan.",
		),
		page: "chatgpt.com/plugins",
		text: address,
	},
	{
		value: "claude_code",
		label: __("Claude Code"),
		steps: __("Run this in your terminal. Then type /mcp in Claude Code to sign in."),
		text: `claude mcp add --transport http frappe-page ${address}`,
	},
	{
		value: "codex",
		label: __("Codex"),
		steps: __(
			"Run this in your terminal, then sign in when your browser opens. If it does not open, run codex mcp login frappe-page.",
		),
		text: `codex mcp add frappe-page --url ${address}`,
	},
	{
		value: "other",
		label: __("Other"),
		steps: __("Add this address as a remote MCP server. The app must support signing in with OAuth."),
		text: address,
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
