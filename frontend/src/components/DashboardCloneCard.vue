<template>
	<SidebarCard
		v-if="available && clone && !dismissed"
		class="m-2 break-words transition-colors hover:bg-surface-gray-1"
		:theme="failed ? 'red' : 'gray'"
		:description="description"
		:action="failed ? retryAction : domainAction"
		:dismissible="!running"
		@dismiss="dismissedFor = clone.name || clone.source_url">
		<template v-if="running" #prefix>
			<LoadingIndicator class="size-4 text-ink-gray-6" />
		</template>
		<!-- the title's button stretches over the card, so a click anywhere on it opens the progress; the card's own
		buttons are positioned after it, so they stay on top -->
		<template #title>
			<button
				type="button"
				class="text-left after:absolute after:inset-0 after:rounded-6 focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-outline-gray-3"
				@click="showProgress = true">
				{{ title }}
			</button>
		</template>
	</SidebarCard>
	<Dialog v-if="clone" v-model="showProgress" :title="title" size="sm" :actions="dialogActions">
		<template #default>
			<div class="flex flex-col gap-4">
				<!-- a failed clone's last step is its error, which then needs no line of its own -->
				<p v-if="failed && description !== latestStep" class="text-p-sm text-ink-gray-7">{{ description }}</p>
				<CloneSteps :limit="8" />
				<p v-if="running" class="text-p-sm text-ink-gray-5">
					{{ __("You can close this and keep working. Your pages show up here once it's done.") }}
				</p>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import CloneSteps from "@/components/CloneSteps.vue";
import { useSiteClone } from "@/composables/useSiteClone";
import { webPages } from "@/data/webPage";
import { answered, asLook, refusal } from "@/utils/cloneStart";
import { isMounted } from "@/utils/frappePage";
import { __ } from "@/translation";
import { getDomains } from "@frappe/cloud-sdk/api";
import { useStorage } from "@vueuse/core";
import { Dialog, LoadingIndicator, SidebarCard, toast } from "frappe-ui";
import type { AlertAction, DialogAction } from "frappe-ui";
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";

const emit = defineEmits<{ openDomains: [] }>();
const { available, clone, done, failed, running, host, latestStep, start, followNewClone } = useSiteClone();
// the clone's name; cards dismissed before it was kept stored its address
const dismissedFor = useStorage("builder_clone_card_dismissed", "");
const dismissed = computed(
	() =>
		!running.value &&
		Boolean(dismissedFor.value) &&
		[clone.value?.name, clone.value?.source_url].includes(dismissedFor.value),
);
const offerDomain = ref(false);
const showProgress = ref(false);
const router = useRouter();

const title = computed(() => {
	if (done.value) return __("{0} is in Builder", [host.value]);
	if (failed.value) return __("Couldn't clone {0}", [host.value]);
	return __("Cloning {0}", [host.value]);
});
const description = computed(() => {
	if (done.value) return __("Its pages are in your dashboard, ready to edit.");
	if (failed.value) return clone.value?.error || __("Something went wrong on our side.");
	return latestStep.value || __("Starting…");
});
// "your domain", not the cloned host: a clone of me.substack.com has no domain of its own to bring. `relative` keeps
// the card's buttons above its title's stretched button.
const domainAction = computed<AlertAction | undefined>(() =>
	offerDomain.value ? ({ label: __("Connect your domain"), onClick: connectDomain, class: "relative" } as AlertAction) : undefined,
);

// a fresh clone of the same address, in the look it had. SidebarCard shows it loading, and takes no second click,
// until retry() settles.
const retryAction = { label: __("Try again"), onClick: retry, class: "relative" } as AlertAction;

// a running clone needs nothing from its owner, so its dialog has no button besides the close
const dialogActions = computed<DialogAction[]>(() => {
	if (done.value) return [{ label: __("Open your pages"), variant: "solid", onClick: openPages }];
	if (failed.value) return [{ label: __("Try again"), variant: "solid", onClick: retry }];
	return [];
});

function openPages({ close }: { close: () => void }) {
	close();
	router.push({ name: "home" });
}
// a start ends within Builder's START_LOCK_SECONDS (300 s) of the click
const START_WAIT_MS = 5 * 60 * 1000;

async function retry() {
	const failedClone = clone.value;
	if (!failedClone) return;
	await start(failedClone.source_url, asLook(failedClone.look)).catch(async (error) => {
		// a lost answer (a 504 while the server goes on) may still have started it; a refused start is checked once
		if (await followNewClone(failedClone.name, answered(error) ? 0 : START_WAIT_MS)) return;
		toast.error(refusal(error) || __("Couldn't start cloning. Try again in a moment."));
	});
}

function connectDomain() {
	// the domains are read again on the next load, so a site that got one there stops being offered it
	offerDomain.value = false;
	emit("openDomains");
}

function readDomains() {
	// a frappe.page site's domains live in its settings, which say what is connected already
	if (isMounted) return (offerDomain.value = true);
	getDomains()
		.then(({ domains }) => (offerDomain.value = domains.every((domain) => domain.is_default)))
		.catch((reason) => console.error("Could not read the domains", reason));
}

watch(done, (isDone) => isDone && readDomains(), { immediate: true });
// a clone that finishes while the dashboard is open made pages after it read them
watch(running, (isRunning, wasRunning) => wasRunning && !isRunning && done.value && webPages.reload());
</script>
