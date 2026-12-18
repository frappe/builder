<template>
	<!-- the dialog would focus (and ring) its close button on open; the panel takes focus instead -->
	<div tabindex="-1" autofocus class="flex flex-col gap-6 text-sm text-ink-gray-7 outline-none">
		<section class="flex flex-col gap-3">
			<div class="flex items-center gap-2">
				<span class="size-2 shrink-0 rounded-full" :class="status.dot" />
				<span class="font-medium" :class="status.text">{{ status.label }}</span>
				<span class="ml-auto truncate font-mono text-xs text-ink-gray-5" :title="modelLabel">
					{{ modelLabel }}
				</span>
			</div>
			<dl class="m-0 grid grid-cols-2 gap-x-6 gap-y-4 rounded-6 bg-surface-gray-1 p-4 sm:grid-cols-4">
				<div v-for="stat in stats" :key="stat.label" class="min-w-0">
					<dt class="text-xs text-ink-gray-5">{{ stat.label }}</dt>
					<dd class="m-0 mt-1 text-lg font-medium tabular-nums" :class="stat.tone || 'text-ink-gray-9'">
						{{ stat.value }}
					</dd>
					<dd v-if="stat.note" class="m-0 mt-0.5 truncate text-xs tabular-nums text-ink-gray-5">
						{{ stat.note }}
					</dd>
				</div>
			</dl>
			<ul v-if="signals.length" class="m-0 flex list-none flex-col gap-1 p-0">
				<li
					v-for="signal in signals"
					:key="signal.text"
					class="flex items-center gap-1.5 text-xs"
					:class="signal.tone === 'bad' ? 'text-ink-red-7' : 'text-ink-amber-7'">
					<span class="lucide-alert-triangle size-3.5 shrink-0" />
					{{ signal.text }}
				</li>
			</ul>
		</section>

		<section v-if="trace.length" class="flex flex-col gap-1">
			<h4 class="text-sm font-medium text-ink-gray-8">Trace</h4>
			<!-- one line per call; a click opens its arguments or the whole reply -->
			<ol class="m-0 flex list-none flex-col p-0">
				<li
					v-for="(round, r) in trace"
					:key="r"
					class="flex gap-3 border-t border-outline-gray-1 py-2 first:border-t-0">
					<span class="w-4 shrink-0 text-right text-xs leading-5 tabular-nums text-ink-gray-4">
						{{ (round.round ?? r) + 1 }}
					</span>
					<div class="flex min-w-0 flex-1 flex-col gap-1">
						<button
							v-for="(tool, t) in round.tools || []"
							:key="t"
							type="button"
							class="flex min-w-0 items-baseline gap-3 text-left font-mono text-xs leading-5 disabled:cursor-default"
							:disabled="!hasArgs(tool.args)"
							@click="toggle(`${r}:${t}`)">
							<span class="shrink-0 text-ink-gray-8">{{ tool.name }}</span>
							<span
								v-if="hasArgs(tool.args)"
								class="min-w-0 flex-1 text-ink-gray-5"
								:class="open.has(`${r}:${t}`) ? 'whitespace-pre-wrap break-all' : 'truncate'">
								{{ open.has(`${r}:${t}`) ? pretty(tool.args) : tool.args }}
							</span>
						</button>
						<button
							v-if="round.text"
							type="button"
							class="break-words text-left text-xs leading-5 text-ink-gray-7"
							:class="open.has(`${r}:text`) ? 'whitespace-pre-wrap' : 'line-clamp-3'"
							@click="toggle(`${r}:text`)">
							{{ round.text }}
						</button>
						<span v-if="!round.tools?.length && !round.text" class="text-xs leading-5 text-ink-gray-4">
							No output
						</span>
					</div>
				</li>
			</ol>
		</section>

		<section v-if="toolFailures.length" class="flex flex-col gap-1.5">
			<h4 class="text-sm font-medium text-ink-red-7">Tool failures</h4>
			<ul class="m-0 flex list-none flex-col gap-1 p-0">
				<li
					v-for="(failure, i) in toolFailures"
					:key="i"
					class="break-words font-mono text-xs text-ink-red-7">
					{{ failure }}
				</li>
			</ul>
		</section>

		<section class="flex flex-col">
			<details v-if="perCall.length" class="group border-t border-outline-gray-2">
				<summary class="flex cursor-pointer list-none items-center gap-2 py-2.5 text-sm text-ink-gray-7">
					<span
						class="lucide-chevron-right size-3.5 text-ink-gray-5 transition-transform group-open:rotate-90" />
					Model calls
					<span class="text-xs tabular-nums text-ink-gray-5">
						{{ perCall.length }} · {{ fmt(tokens.prompt_tokens) }} in ·
						{{ fmt(tokens.completion_tokens) }} out
					</span>
				</summary>
				<table class="mb-3 w-full text-xs tabular-nums text-ink-gray-6">
					<thead class="text-ink-gray-5">
						<tr>
							<th class="pb-1 text-left font-normal">Call</th>
							<th class="pb-1 text-right font-normal">In</th>
							<th class="pb-1 text-right font-normal">Cached</th>
							<th class="pb-1 text-right font-normal">Out</th>
						</tr>
					</thead>
					<tbody>
						<tr v-for="(call, i) in perCall" :key="i">
							<td class="py-0.5">{{ i + 1 }}</td>
							<td class="py-0.5 text-right">{{ fmt(call.prompt) }}</td>
							<td class="py-0.5 text-right">{{ call.cached ? fmt(call.cached) : "–" }}</td>
							<td class="py-0.5 text-right">{{ fmt(call.completion) }}</td>
						</tr>
					</tbody>
				</table>
			</details>
			<details class="group border-t border-outline-gray-2">
				<summary class="flex cursor-pointer list-none items-center gap-2 py-2.5 text-sm text-ink-gray-7">
					<span
						class="lucide-chevron-right size-3.5 text-ink-gray-5 transition-transform group-open:rotate-90" />
					Raw JSON
					<button
						type="button"
						class="ml-auto inline-flex items-center gap-1 text-xs text-ink-gray-5 hover:text-ink-gray-8"
						@click.prevent="copyRaw">
						<span :class="copied ? 'lucide-check' : 'lucide-copy'" class="size-3" />
						{{ copied ? "Copied" : "Copy" }}
					</button>
				</summary>
				<pre
					class="mb-3 max-h-64 overflow-auto rounded-6 bg-surface-gray-1 p-3 font-mono text-xs leading-snug text-ink-gray-7"
					>{{ rawJson }}</pre>
			</details>
		</section>
	</div>
</template>

<script setup lang="ts">
import { contextUsageOf } from "@/components/ai/contextUsage";
import { computed, ref } from "vue";

const props = defineProps<{ debug: Record<string, any> | null }>();

const fmt = (v: number) => (v || 0).toLocaleString();

const STOP_META: Record<string, { label: string; tone: "good" | "bad" }> = {
	model_finished: { label: "Finished", tone: "good" },
	end_turn: { label: "Finished", tone: "good" },
	generated: { label: "Page generated", tone: "good" },
	max_rounds: { label: "Stopped at the step limit", tone: "bad" },
	time_limit: { label: "Stopped at the time limit", tone: "bad" },
	refused: { label: "Refused", tone: "bad" },
};
const TONES = {
	good: { text: "text-ink-gray-8", dot: "bg-surface-green-7" },
	bad: { text: "text-ink-red-7", dot: "bg-surface-red-7" },
	unknown: { text: "text-ink-gray-8", dot: "bg-surface-gray-5" },
};

const tokens = computed(() => props.debug?.tokens || {});
const trace = computed<any[]>(() => props.debug?.trace || []);
const perCall = computed<any[]>(() => tokens.value.per_call || []);
const toolFailures = computed<string[]>(() => props.debug?.toolFailures || []);

const modelLabel = computed(() => (props.debug?.loopModel || "?").replace(/^openrouter\//, ""));

const status = computed(() => {
	const reason = props.debug?.stopReason;
	const meta = STOP_META[reason];
	return { label: meta?.label || reason || "Unknown", ...TONES[meta?.tone || "unknown"] };
});

const stats = computed(() => {
	const d = props.debug || {};
	const t = tokens.value;
	const cached =
		t.prompt_tokens && t.cached_tokens ? Math.round((t.cached_tokens / t.prompt_tokens) * 100) : 0;
	const calls = t.calls || perCall.value.length;
	const context = contextUsageOf(d);
	return [
		{ label: "Tokens", value: fmt(t.total_tokens), note: cached ? `${cached}% cached` : "" },
		{ label: "Time", value: `${((d.elapsedMs || 0) / 1000).toFixed(1)}s`, note: "" },
		{
			label: "Rounds",
			value: `${d.rounds ?? trace.value.length}`,
			note: calls ? `${calls} model call${calls === 1 ? "" : "s"}` : "",
		},
		context
			? {
					label: "Context",
					value: `${context.pct}%`,
					note: `${fmt(context.used)} of ${fmt(context.total)}`,
					tone: context.pct > 85 ? "text-ink-amber-7" : "",
				}
			: { label: "Context", value: "–", note: "" },
	];
});

const signals = computed(() => {
	const d = props.debug || {};
	const out: { text: string; tone: "bad" | "warn" }[] = [];
	if ((d.finishReasons || []).includes("length"))
		out.push({ text: "A reply was cut off at max_tokens", tone: "bad" });
	if (d.argsRepaired > 0) out.push({ text: `Tool arguments repaired ×${d.argsRepaired}`, tone: "warn" });
	if (d.streamRetries > 0)
		out.push({ text: `${d.streamRetries} stream retr${d.streamRetries === 1 ? "y" : "ies"}`, tone: "warn" });
	return out;
});

// An args blob worth showing (not empty / "{}").
const hasArgs = (args: unknown) => {
	const s = String(args ?? "").trim();
	return s.length > 0 && s !== "{}" && s !== "null";
};

// Arguments arrive as one line of JSON, sometimes cut short; whole ones open indented.
function pretty(args: unknown): string {
	try {
		return JSON.stringify(JSON.parse(String(args)), null, 2);
	} catch {
		return String(args);
	}
}

const open = ref(new Set<string>());
function toggle(key: string) {
	const next = new Set(open.value);
	next.has(key) ? next.delete(key) : next.add(key);
	open.value = next;
}

const rawJson = computed(() => JSON.stringify(props.debug || {}, null, 2));
const copied = ref(false);
function copyRaw() {
	if (!navigator.clipboard) return;
	navigator.clipboard.writeText(rawJson.value).then(() => {
		copied.value = true;
		setTimeout(() => (copied.value = false), 1500);
	});
}
</script>
