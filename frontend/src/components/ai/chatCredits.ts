import { api } from "@/components/ai/commands/shared";
import {
	type CreditsEvent,
	type SiteAllowance,
	type SiteCredits,
	applyCreditsEvent,
	creditsTone,
	turnEnded,
	turnStarted,
	withAllowance,
} from "@/components/ai/credits";
import { computed, ref } from "vue";

/** The chat's view of the site's credits: fetched (the controller asks when the panel opens and after each
 * turn) and moved live by the running turn's `ai_chat_credits` events. Null wherever the host doesn't
 * count credits. */
export class ChatCredits {
	readonly allowance = ref<SiteAllowance | null>(null);
	readonly state = ref<SiteCredits | null>(null);
	readonly spent = computed(() => !!this.state.value && creditsTone(this.state.value) === "out");
	// only the newest fetch lands
	private asked = 0;
	// an event came during the fetch: its numbers are newer than the fetch's
	private moved = false;

	refresh = async () => {
		const asked = ++this.asked;
		this.moved = false;
		const allowance = await api<SiteAllowance | null>("builder.ai.api.get_site_ai_allowance").catch(
			() => null,
		);
		if (asked !== this.asked) return;
		this.allowance.value = allowance;
		if (!this.moved) this.state.value = withAllowance(this.state.value, allowance);
	};

	/** `own`: the event is this chat's turn, whose tally the ring shows. */
	onEvent(event: CreditsEvent, own: boolean) {
		this.moved = true;
		this.state.value = applyCreditsEvent(this.state.value, event, own);
	}

	turnStarted() {
		this.state.value = turnStarted(this.state.value);
	}

	turnEnded() {
		this.state.value = turnEnded(this.state.value);
	}
}
