import { onLongPress } from "@vueuse/core";
import { DirectiveBinding } from "vue";

// pointer events, so a finger's hold counts too. A scroll cancels the hold, as it ends with pointerleave
const vOnClickAndHold = {
	mounted(el: HTMLElement, binding: DirectiveBinding) {
		onLongPress(el, () => binding.value(), { delay: 300 });
	},
};

export default vOnClickAndHold;
