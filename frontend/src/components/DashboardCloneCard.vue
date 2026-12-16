<template>
	<SidebarCard
		v-if="available && clone && !dismissed"
		class="m-2 break-words"
		:theme="failed ? 'red' : 'gray'"
		:title="title"
		:description="description"
		:action="failed ? retryAction : domainAction"
		:dismissible="!running"
		@dismiss="dismissedFor = clone.name || clone.source_url" />
</template>

<script setup lang="ts">
import { useSiteClone } from "@/composables/useSiteClone";
import { answered, asLook, refusal } from "@/utils/cloneStart";
import { isMounted } from "@/utils/frappePage";
import { __ } from "@/translation";
import { getDomains } from "@frappe/cloud-sdk/api";
import { useStorage } from "@vueuse/core";
import { SidebarCard, toast } from "frappe-ui";
import { computed, ref, watch } from "vue";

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
// "your domain", not the cloned host: a clone of me.substack.com has no domain of its own to bring
const domainAction = computed(() =>
	offerDomain.value ? { label: __("Connect your domain"), onClick: connectDomain } : undefined,
);

// a fresh clone of the same address, in the look it had. SidebarCard shows it loading, and takes no second click,
// until retry() settles.
const retryAction = { label: __("Try again"), onClick: retry };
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
</script>
