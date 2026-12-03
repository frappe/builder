"""A turn's time budget.

A turn runs as one background job, and the job's timeout used to be its only clock. RQ
raises that timeout inside whatever the turn is doing, usually a provider's stream read,
which wraps it as a connection error the retry took for a network blip. A minute later RQ
killed the work horse: no reply, no locks released, the chat left "working".

So the loop keeps its own budget, short of the job's timeout (llm.Effort.turn_budget). It
starts no round or page build that can't finish in time, stops a stream that runs past it,
and ends the turn with what is done and an offer to continue. RQ's timeout is left as a
backstop for a step that hangs where the loop can't look.
"""

import time

# A round on a slow model takes up to ~3 minutes; a longer one (a page build) says
# nothing about the next.
ROUND_RESERVE_CAP = 180
# A page build streams a whole page and has taken over 6 minutes on Opus.
GENERATION_RESERVE = 480


class OutOfTime(Exception):
	"""The turn's budget is spent: end it with what is done, and offer to continue."""


class TurnClock:
	def __init__(self, budget: float):
		self.deadline = time.monotonic() + budget
		self.round_started: float | None = None
		self.longest_round = 0.0

	def left(self) -> float:
		return self.deadline - time.monotonic()

	def expired(self) -> bool:
		return self.left() <= 0

	def start_round(self) -> None:
		"""Raise OutOfTime unless a round as long as the longest one so far still fits."""
		now = time.monotonic()
		if self.round_started is not None:
			self.longest_round = max(self.longest_round, now - self.round_started)
		if self.left() <= min(self.longest_round, ROUND_RESERVE_CAP):
			raise OutOfTime
		self.round_started = now

	def start_generation(self) -> None:
		"""Raise OutOfTime unless a whole page build still fits; the next turn starts it fresh."""
		if self.left() < GENERATION_RESERVE:
			raise OutOfTime
