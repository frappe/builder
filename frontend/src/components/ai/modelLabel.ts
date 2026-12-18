/** A model's name as the composer shows it, where room is short: no vendor in front ("Anthropic: "),
 * and no "Claude" before Opus, Sonnet, Haiku or Fable, which name the model alone. */
export function shortModelLabel(label: string): string {
	return label.replace(/^[A-Za-z][\w .-]*:\s+/, "").replace(/^Claude\s+(?=(Opus|Sonnet|Haiku|Fable)\b)/, "");
}
