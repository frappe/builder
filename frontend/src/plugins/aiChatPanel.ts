import { defineAsyncComponent } from "vue";

/** Bob's chat panel, for a plugin's own view. It brings its own markdown and sanitiser stack, so it loads when shown. */
export const AIChatPanel = defineAsyncComponent(() => import("@/components/BuilderAIChatPanel.vue"));
