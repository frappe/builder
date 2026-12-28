"""Claude's thinking, kept for the rest of a turn.

A tool round sends back only its text and tool calls unless it also sends the round's
thinking. Without it, each round plans again from the tool results, and a long build
forgets the plan it made at the start. Anthropic's API takes the signed thinking blocks
back and continues from them; other routes stream none.
"""

from builder.ai import llm


class RoundThinking:
	"""The thinking blocks of one streamed round, rebuilt from its deltas. A thinking
	block streams as text chunks and ends with its signature; a redacted one arrives whole."""

	def __init__(self):
		self.blocks: list[dict] = []
		self.text: list[str] = []

	@staticmethod
	def kept_for(model: str) -> bool:
		"""Whether the loop model's rounds send their thinking back: litellm calls Anthropic's own API."""
		return llm.route(model, None)[0].startswith("anthropic/")

	def read(self, delta) -> None:
		for block in getattr(delta, "thinking_blocks", None) or []:
			if block.get("type") == "redacted_thinking":
				self.blocks.append(dict(block))
			elif signature := block.get("signature"):
				# litellm's own text here joins every block of the response, so use this block's
				self.blocks.append(
					{"type": "thinking", "thinking": "".join(self.text), "signature": signature}
				)
				self.text = []
			else:
				self.text.append(block.get("thinking") or "")
