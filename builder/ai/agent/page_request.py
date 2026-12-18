"""What the page writer is given.

generate_page's markup is written by a model call of its own, which knows only what it is handed here:
the chat so far, the user's message this turn (and the option it picked, when it answers a card), what the
turn read and found, and the agent's brief.
"""

from typing import TYPE_CHECKING

from builder.ai.agent.artifact import (
	brief_image_parts,
	found_photo_list,
	found_video_list,
	may_reach_web,
	reference_geometry,
)
from builder.ai.agent.tools.sketches import Sketch, choice_options
from builder.ai.host_policy import with_rules
from builder.ai.models import ModelRegistry
from builder.ai.prompts import Prompts
from builder.ai.session import AISession

if TYPE_CHECKING:
	from builder.ai.agent.registry import ToolContext

# What the writer gets of the pages read_url read this turn, all told: their gist, as the brief carries
# what the page takes from them.
SOURCE_CHARS = 4000


def fresh_messages(ctx: "ToolContext", brief: str) -> list[dict]:
	"""A conversation of the writer's own: the generation rules, the chat so far as text, this turn's
	message and what the turn found, then the brief."""
	messages: list[dict] = [
		# 1h TTL: the generation system prompt is identical across every build on
		# the site, so it stays a cache read from one page build to the next.
		{
			"role": "system",
			"content": with_rules(Prompts.GENERATION),
			"cache_control": {"type": "ephemeral", "ttl": "1h"},
		},
	]
	# Prior conversation (incl. the approved plan) as proper role-tagged turns, with
	# the newest attached images re-shown — a reference design pasted on an earlier
	# turn must reach the step that actually draws the page.
	history = AISession.build_context_messages_from_id(
		ctx.session_id, include_images=ModelRegistry.supports_vision(ctx.model)
	)
	messages.extend(without_mockups(message) for message in history)
	if request := this_turn(ctx):
		messages.append({"role": "user", "content": request})
	# The photos this turn actually found. Without them the generator can only use
	# urls the model retyped into the brief, which is why pages came back with one
	# photo or none: transcribing urls by hand is work, so it mostly didn't happen.
	# Then the geometry of reference pages read this turn, which the brief alone cannot carry.
	for found in (found_photo_list(ctx), found_video_list(ctx), reference_geometry(ctx), pages_read(ctx)):
		if found:
			messages.append({"role": "user", "content": found})
	if brief:
		messages.append(build_message(ctx, brief))
	return messages


def build_message(ctx: "ToolContext", brief: str) -> dict:
	build_text = f"Build this page now:\n{brief}"
	# The documents attached THIS turn are what the page is often made of (a menu, a CV),
	# and every model reads their text. Vision models also get the reference/hero images
	# themselves, not just their URLs: the user's attached image for THIS turn, plus the
	# brief's marker images. Text-only models keep working from the marker URLs.
	parts: list[dict] = ctx.documents.parts()
	if ModelRegistry.supports_vision(ctx.model):
		parts.extend(ctx.images.parts())
		parts.extend(brief_image_parts(brief, skip=ctx.images.file_urls(), web=may_reach_web(ctx)))
	if parts:
		return {"role": "user", "content": [{"type": "text", "text": build_text}, *parts]}
	return {"role": "user", "content": build_text}


def this_turn(ctx: "ToolContext") -> str:
	"""The user's message this turn, which the chat's history leaves out, and what it picked on a card.
	With the card's mockups gone from the history, the one picked comes with the answer."""
	prompt = (getattr(ctx, "prompt", "") or "").strip()
	if not prompt:
		return ""
	answer = CardAnswer.to(ctx.session_id, prompt)
	return f"THE USER'S MESSAGE THIS TURN:\n{prompt}" + (f"\n\n{answer.note(mockups=True)}" if answer else "")


def without_mockups(message: dict) -> dict:
	"""A card in the history without the mockups' markup it keeps: the writer would take any of them for
	the plan, when only the one the user picked is."""
	if message.get("role") != "assistant" or not isinstance(message.get("content"), str):
		return message
	return {**message, "content": Sketch.without_replay(message["content"])}


def pages_read(ctx: "ToolContext") -> str:
	"""The pages read_url read this turn, the source the brief was drawn from, each cut to its share of
	SOURCE_CHARS."""
	reads = getattr(ctx, "web_reads", None) or []
	if not reads:
		return ""
	share = SOURCE_CHARS // len(reads)
	shortened = [read if len(read) <= share else f"{read[:share]}…" for read in reads]
	return "PAGES READ THIS TURN, the source behind the brief (their text, shortened):\n\n" + "\n\n".join(
		shortened
	)


class CardAnswer:
	"""The user's message as the answer to the card Bob's latest reply asked: the options it picked."""

	def __init__(self, question: str, picked: list[str], mockups: dict[str, str]):
		self.question = question
		self.picked = picked
		# the markup the card's history kept for each picked option that had a mockup
		self.mockups = mockups

	@classmethod
	def to(cls, session_id: str | None, message: str) -> "CardAnswer | None":
		"""The answer `message` gives when the latest reply was a card of options. An option is picked when
		the message holds its label, as a tapped one sends it; of two labels one holds, the longer."""
		card = AISession.open_card(session_id)
		options = choice_options(card["metadata"].get("ui")) if card else []
		labels = [str(option.get("label") or "").strip() for option in options]
		if not any(labels):
			return None
		named = [label for label in labels if label and label.lower() in message.lower()]
		picked = [
			label
			for label in named
			if not any(label != other and label.lower() in other.lower() for other in named)
		]
		mockups = {
			label: markup for label in picked if (markup := Sketch.replayed(card["content"], label, labels))
		}
		return cls(card["metadata"].get("text") or "", picked, mockups)

	def note(self, mockups: bool) -> str:
		"""What the writer is told of the answer, with the picked mockups' markup when it lacks them."""
		asked = (
			f'The user\'s message answers your card "{self.question}"'
			if self.question
			else "The user's message answers your card"
		)
		if not self.picked:
			return f"{asked} in their own words, naming none of its options."
		names = " and ".join(f'"{label}"' for label in self.picked)
		note = f"{asked}: they picked {names}. Build what they picked; the card's other options are not the plan."
		if mockups:
			note += "".join(
				f"\n\nThe mockup of {label}, the look they picked:\n{markup}"
				for label, markup in self.mockups.items()
			)
		return note
