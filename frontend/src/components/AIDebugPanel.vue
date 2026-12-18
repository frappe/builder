<template>
	<!-- the dialog would focus (and ring) its close button on open; the panel takes focus instead -->
	<div tabindex="-1" autofocus class="flex flex-col gap-4 text-sm text-ink-gray-7 outline-none">
		<p class="flex flex-wrap gap-x-1.5 tabular-nums text-ink-gray-5">
			<template v-for="(part, i) in summary" :key="i">
				<span v-if="i" aria-hidden="true">·</span>
				<span :class="part.tone">{{ part.text }}</span>
			</template>
		</p>

		<!-- only what went wrong: a turn that finished cleanly shows none -->
		<ul v-if="problems.length" class="m-0 flex list-none flex-col gap-1 p-0">
			<li
				v-for="(problem, i) in problems"
				:key="i"
				class="flex items-baseline gap-1.5 break-words text-xs"
				:class="problem.bad ? 'text-ink-red-7' : 'text-ink-amber-7'">
				<span class="lucide-alert-triangle size-3 shrink-0 translate-y-0.5" />
				{{ problem.text }}
			</li>
		</ul>

		<!-- one line per call, a rule between rounds; a click opens its arguments or the whole reply -->
		<ol v-if="trace.length" class="m-0 flex list-none flex-col p-0">
			<li v-for="(round, r) in trace" :key="r" class="border-t border-outline-gray-1 py-2 first:border-t-0">
				<div class="flex min-w-0 flex-col gap-1">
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

		<div class="flex flex-col">
			<details v-if="perCall.length" class="group border-t border-outline-gray-2">
				<summary class="flex cursor-pointer list-none items-center gap-2 py-2.5 text-ink-gray-7">
					<span
						class="lucide-chevron-right size-3.5 text-ink-gray-5 transition-transform group-open:rotate-90" />
					{{ perCall.length }} model call{{ perCall.length === 1 ? "" : "s" }}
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
				<summary class="flex cursor-pointer list-none items-center gap-2 py-2.5 text-ink-gray-7">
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
		</div>
	</div>
</template>

<script setup lang="ts">
import { contextUsageOf } from "@/components/ai/contextUsage";
import { computed, ref } from "vue";

const props = defineProps<{ debug: Record<string, any> | null }>();

const fmt = (v: number) => (v || 0).toLocaleString();

// a turn ends one of these ways when it finishes cleanly; any other way is worth a line
const FINISHED = new Set(["model_finished", "end_turn", "generated"]);
const STOPPED: Record<string, string> = {
	max_rounds: "Stopped at the step limit",
	time_limit: "Stopped at the time limit",
	refused: "The model refused",
};

const tokens = computed(() => props.debug?.tokens || {});
const trace = computed<any[]>(() => props.debug?.trace || []);
const perCall = computed<any[]>(() => tokens.value.per_call || []);

/** One line: which model, what it took. */
const summary = computed(() => {
	const d = props.debug || {};
	const t = tokens.value;
	const cached =
		t.prompt_tokens && t.cached_tokens ? Math.round((t.cached_tokens / t.prompt_tokens) * 100) : 0;
	const context = contextUsageOf(d);
	return [
		{ text: (d.loopModel || "?").replace(/^openrouter\//, "") },
		{ text: `${fmt(t.total_tokens)} tokens` },
		cached && { text: `${cached}% cached` },
		{ text: `${((d.elapsedMs || 0) / 1000).toFixed(1)}s` },
		context && {
			text: `${context.pct}% of context`,
			tone: context.pct > 85 ? "text-ink-amber-7" : "",
		},
	].filter(Boolean) as { text: string; tone?: string }[];
});

const problems = computed(() => {
	const d = props.debug || {};
	const out: { text: string; bad?: boolean }[] = [];
	if (d.stopReason && !FINISHED.has(d.stopReason))
		out.push({ text: STOPPED[d.stopReason] || `Stopped: ${d.stopReason}`, bad: true });
	if ((d.finishReasons || []).includes("length"))
		out.push({ text: "A reply was cut off at max_tokens", bad: true });
	for (const failure of d.toolFailures || []) out.push({ text: failure, bad: true });
	if (d.argsRepaired > 0) out.push({ text: `Tool arguments repaired ×${d.argsRepaired}` });
	if (d.streamRetries > 0)
		out.push({ text: `${d.streamRetries} stream retr${d.streamRetries === 1 ? "y" : "ies"}` });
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
