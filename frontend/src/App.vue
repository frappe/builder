<template>
	<div>
		<router-view v-slot="{ Component }">
			<keep-alive>
				<component :is="Component" />
			</keep-alive>
		</router-view>
		<!-- Bob's one chat panel, which moves into the slot of the screen on display -->
		<GlobalBobPanel v-if="!editorDemo" />
		<UseDark attribute="data-theme"></UseDark>
		<FrappeUIProvider />
	</div>
</template>
<script setup lang="ts">
import type { PageCanvas } from "@/components/ai/toolDispatch";
import GlobalBobPanel from "@/components/GlobalBobPanel.vue";
import useBuilderStore from "@/stores/builderStore";
import usePageStore from "@/stores/pageStore";
import { __ } from "@/translation";
import { UseDark } from "@vueuse/components";
import { useTitle } from "@vueuse/core";
import { editorDemo } from "@/utils/editorDemo";
import { useSiteReadOnlyNotice } from "@/utils/useSiteReadOnlyNotice";
import { FrappeUIProvider } from "frappe-ui";
import { computed, provide, ref } from "vue";
import { useRoute } from "vue-router";
import { sessionUser } from "./router";
import { sendPendingPersonaSurvey } from "@/utils/personaSurvey";

// do not remove this
const builderStore = useBuilderStore();
const pageStore = usePageStore();
const route = useRoute();

provide("sessionUser", sessionUser);
// the editor's canvas, set by the editor: Bob's panel lives here, outside the editor
provide<PageCanvas>("pageCanvas", ref(null));
sendPendingPersonaSurvey();

const title = computed(() => {
	return pageStore.activePage && route.name !== "home"
		? `${pageStore.activePage.page_title || __("Untitled")} | Builder`
		: "Frappe Builder";
});

useTitle(title);

useSiteReadOnlyNotice();
</script>
