/** A model's name as Bob's composer and model menu show it: no vendor in front ("Anthropic: "),
 * and no "Claude" before Opus, Sonnet, Haiku or Fable, which name the model alone. */
export function shortModelLabel(label: string): string {
	return label.replace(/^[A-Za-z][\w .-]*:\s+/, "").replace(/^Claude\s+(?=(Opus|Sonnet|Haiku|Fable)\b)/, "");
}
