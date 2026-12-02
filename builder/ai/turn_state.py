"""Where a chat session's turn is: queued, running, or nothing.

Kept in the cache beside the session lock (builder/ai/locks.py). The lock says a turn may run; the
heartbeat says its job is still alive. A job a restart or an OOM kill took down never runs its
finally, so its lock would hold the session "running" until the TTL ran out (11 to 31 minutes). With
the heartbeat gone the turn stops counting within HEARTBEAT_TTL instead, and the next look at the
session frees what the dead job held.

A turn is queued from when the request that queued its job commits until the job starts. Stop on a
queued turn marks it cancelled, and its job ends as it starts, before any model call. The mark is the
job's, by its turn ticket (builder/ai/turns.py): a turn the user sends next writes a record of its own,
and must neither undo the mark nor be stopped by it.

Three keys per session, all scoped to the site:
- `builder_ai_turn:<session>`, the record: {state: "queued", since, cancelled, ticket, job} while the job
  waits (`job` its RQ id: a job that failed before it ran the turn, or that a restart lost, leaves the
  turn queued no more once QUEUED_GRACE has passed),
  then {state: "running", since, token, heartbeat, locks, steps}. `token` is the session lock's,
  `heartbeat: 1` says a heartbeat runs beside it, `locks` are the page locks the turn holds, so a reap
  frees those too, and `steps` is the turn's timeline so far (capped), for a chat that opens or comes
  back mid-turn. It holds only what the user's own socket was sent, and is gone when the turn ends.
  Just before the turn sends its end it says {state: "ended"}: the chat reloads on that end while the
  job still holds the lock for a moment, and must find the turn over.
- `builder_ai_turn_alive:<session>`, set for HEARTBEAT_TTL and refreshed every HEARTBEAT_EVERY.
- `builder_ai_turn_stops:<session>`, the tickets of the turns stopped while they were queued.

A lock held with no record, or a record without the heartbeat flag, is a turn started by code from
before the heartbeat (or one between taking the lock and writing its record): it counts as running,
and its lock lapses by TTL as it always did.

Nothing here may fail a turn: every call is best effort, and a Redis error reads as the lock alone says.
"""

import functools
import json
import logging
import threading
import time

import frappe

from builder.ai import locks

HEARTBEAT_TTL = 45
HEARTBEAT_EVERY = 15
# A finished thinking step carries its whole reasoning: older steps keep this much of it, and the
# record stays under RECORD_CHARS.
STEP_TEXT_CHARS = 2000
RECORD_CHARS = 64_000
# why a chat asks turn_status, as it says it; anything else is logged as "other"
CHECK_REASONS = frozenset({"reconnect", "visible", "silence"})
# how long a stop is kept when its queued record somehow has no expiry of its own
STOP_TTL = 3600
# a queued record younger than this is trusted without asking RQ: its job is enqueued just after it
QUEUED_GRACE = 60

logger = frappe.logger("builder.ai.turns")
logger.setLevel(logging.INFO)

# 0: no lock, or one whose turn has sent its end and only has the lock left to let go of. 1: running.
# 2: the job is dead, and its lock and record are gone (the record is returned, for the page locks it
# held). Dead means the record says a heartbeat runs, under this very lock, and the heartbeat has lapsed.
STATUS = """
local token = redis.call('get', KEYS[1])
if not token then return {0} end
local raw = redis.call('get', KEYS[2])
if not raw then return {1} end
local ok, record = pcall(cjson.decode, raw)
if not (ok and type(record) == 'table' and record.token == token) then return {1} end
if record.heartbeat == 1 and redis.call('exists', KEYS[3]) == 0 then
	redis.call('del', KEYS[1], KEYS[2])
	return {2, raw}
end
if record.state == 'ended' then return {0} end
return {1}
"""
# Whether the record is another turn's: one queued since, or one running under another lock.
NEWER = """
local function newer(raw, ticket, token)
	if not raw then return false end
	local ok, record = pcall(cjson.decode, raw)
	if not (ok and type(record) == 'table') then return false end
	if record.state == 'queued' then return (record.ticket or '') ~= ticket end
	if record.state == 'running' then return record.token ~= token end
	return false
end
"""
# A turn stopped while it was queued (ARGV[5] its ticket) is not started: its record says ended
# (ARGV[4]), and the job ends.
START = (
	NEWER
	+ """
if redis.call('srem', KEYS[3], ARGV[5]) == 1 then
	if not newer(redis.call('get', KEYS[1]), ARGV[5], ARGV[6]) then
		redis.call('set', KEYS[1], ARGV[4], 'EX', ARGV[2])
	end
	return 0
end
redis.call('set', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('set', KEYS[2], 1, 'EX', ARGV[3])
return 1
"""
)
# Before a job takes the session: 0 when its turn (ARGV[1] its ticket) wasn't stopped, 1 when it was
# and its record is gone with it, 2 when it was and a newer turn has the session's record.
STOPPED = (
	NEWER
	+ """
if redis.call('srem', KEYS[2], ARGV[1]) == 0 then return 0 end
local raw = redis.call('get', KEYS[1])
if newer(raw, ARGV[1], '') then return 2 end
if raw then redis.call('del', KEYS[1]) end
return 1
"""
)
CANCEL_QUEUED = """
local raw = redis.call('get', KEYS[1])
if not raw then return 0 end
local ok, record = pcall(cjson.decode, raw)
if not (ok and type(record) == 'table' and record.state == 'queued') then return 0 end
record.cancelled = 1
local ttl = redis.call('pttl', KEYS[1])
if ttl <= 0 then ttl = tonumber(ARGV[1]) * 1000 end
redis.call('set', KEYS[1], cjson.encode(record), 'PX', ttl)
redis.call('sadd', KEYS[2], record.ticket or '')
if redis.call('pttl', KEYS[2]) < ttl then redis.call('pexpire', KEYS[2], ttl) end
return 1
"""
# Only the job's own queued record (ARGV[1] its ticket): a turn queued after it keeps its own.
DROP_QUEUED = """
local raw = redis.call('get', KEYS[1])
if not raw then return 0 end
local ok, record = pcall(cjson.decode, raw)
if ok and type(record) == 'table' and record.state == 'queued' and (record.ticket or '') == ARGV[1] then
	return redis.call('del', KEYS[1])
end
return 0
"""
# The record goes only while it is this turn's: a turn queued meanwhile keeps its own. The heartbeat
# goes unless another turn holds the session (KEYS[3]): this one was taken for dead, and the beat is
# that turn's.
END = """
local raw = redis.call('get', KEYS[1])
if raw then
	local ok, record = pcall(cjson.decode, raw)
	if ok and type(record) == 'table' and record.token == ARGV[1] then redis.call('del', KEYS[1]) end
end
local holder = redis.call('get', KEYS[3])
if not holder or holder == ARGV[1] then redis.call('del', KEYS[2]) end
return 1
"""


def best_effort(default=None):
	"""A Redis error here must never fail a turn or a request: log it and answer `default`."""

	def wrap(fn):
		@functools.wraps(fn)
		def call(*args, **kwargs):
			try:
				return fn(*args, **kwargs)
			except Exception:
				logger.warning(f"TurnState.{fn.__name__} failed", exc_info=True)
				return default

		return call

	return wrap


class TurnState:
	@staticmethod
	def record_key(session_id: str) -> str:
		return f"builder_ai_turn:{session_id}"

	@staticmethod
	def alive_key(session_id: str) -> str:
		return f"builder_ai_turn_alive:{session_id}"

	@staticmethod
	def stops_key(session_id: str) -> str:
		return f"builder_ai_turn_stops:{session_id}"

	@classmethod
	def stops(cls, session_id: str) -> str:
		return frappe.cache().make_key(cls.stops_key(session_id))

	@classmethod
	def keys(cls, session_id: str) -> tuple[str, str]:
		cache = frappe.cache()
		return cache.make_key(cls.record_key(session_id)), cache.make_key(cls.alive_key(session_id))

	@classmethod
	def queued(cls, session_id: str, ttl: int, ticket: str | None = None, job_id: str | None = None) -> None:
		"""Record a turn queued for `session_id`, its job `job_id` holding `ticket`, once the request
		commits: a rolled-back one queued nothing. Call it before the job is enqueued after the commit,
		so the record is there first."""
		# best effort inside the callback too: frappe 15 and 16 don't catch an after_commit callback
		# that raises, and it would fail the request's commit
		frappe.db.after_commit.add(lambda: cls.write_queued(session_id, ttl, ticket, job_id))

	@classmethod
	@best_effort()
	def write_queued(
		cls, session_id: str, ttl: int, ticket: str | None = None, job_id: str | None = None
	) -> None:
		record = {"state": "queued", "since": time.time(), "cancelled": 0, "ticket": ticket or ""}
		if job_id:
			record["job"] = job_id
		frappe.cache().set(cls.keys(session_id)[0], json.dumps(record), ex=ttl)

	@classmethod
	@best_effort(default=False)
	def cancel_queued(cls, session_id: str) -> bool:
		"""Stop the turn waiting for a worker: its job, by its ticket, ends as it starts. False when
		no turn is queued."""
		keys = (cls.keys(session_id)[0], cls.stops(session_id))
		return bool(frappe.cache().eval(CANCEL_QUEUED, 2, *keys, STOP_TTL))

	@classmethod
	@best_effort()
	def drop_queued(cls, session_id: str, ticket: str | None = None) -> None:
		"""Forget the queued turn whose job, holding `ticket`, won't run it, so the chat doesn't wait
		on it."""
		frappe.cache().eval(DROP_QUEUED, 1, cls.keys(session_id)[0], ticket or "")

	@classmethod
	@best_effort()
	def stopped(cls, session_id: str, ticket: str | None) -> str | None:
		"""Whether Stop came for the turn of the job holding `ticket` while it was queued: None if
		not, "stopped" if so, "superseded" if so and the user has sent a turn since, which the
		session's record is now about."""
		keys = (cls.keys(session_id)[0], cls.stops(session_id))
		found = frappe.cache().eval(STOPPED, 2, *keys, ticket or "")
		return {1: "stopped", 2: "superseded"}.get(int(found or 0))

	@classmethod
	@best_effort()
	def running(cls, session_id: str, token: str, ttl: int, ticket: str | None = None) -> dict | None:
		"""Record the turn whose job, holding `ticket`, just took the session lock with `token`, and
		beat once. Returns the record, which the job keeps up to date (save); its state is
		"cancelled" when Stop came while the turn was queued, and then the record says the turn has
		ended."""
		record = {"state": "running", "since": time.time(), "token": token, "heartbeat": 1, "locks": []}
		ended = json.dumps({"state": "ended", "since": record["since"], "token": token})
		keys = (*cls.keys(session_id), cls.stops(session_id))
		args = (json.dumps(record), ttl, HEARTBEAT_TTL, ended, ticket or "", token)
		if not frappe.cache().eval(START, 3, *keys, *args):
			return {"state": "cancelled"}
		return record

	@classmethod
	@best_effort()
	def save(cls, session_id: str, record: dict, ttl: int, steps: list[dict] | None = None) -> None:
		"""Write a running turn's record again, with its `steps` so far. Only over one that is there:
		an ended or reaped turn stays gone."""
		if steps is not None:
			record["steps"] = capped(steps)
		frappe.cache().set(cls.keys(session_id)[0], json.dumps(record, default=str), ex=ttl, xx=True)

	@classmethod
	@best_effort()
	def ending(cls, session_id: str, record: dict, ttl: int) -> None:
		"""The turn is about to send its end: from here it no longer counts as running, though its job
		still holds the lock for a moment. The chat reloads the session on that end, and must not
		find the turn still running."""
		record["state"] = "ended"
		frappe.cache().set(cls.keys(session_id)[0], json.dumps(record, default=str), ex=ttl, xx=True)

	@classmethod
	@best_effort()
	def end(cls, session_id: str, token: str | None) -> None:
		"""The turn holding the session lock with `token` is over."""
		cache = frappe.cache()
		lock_key = cache.make_key(locks.session_key(session_id))
		cache.eval(END, 3, *cls.keys(session_id), lock_key, token or "")

	@classmethod
	def read(cls, session_id: str) -> dict | None:
		raw = frappe.cache().get(cls.keys(session_id)[0])
		return json.loads(raw) if raw else None

	@classmethod
	def turn(cls, session_id: str) -> dict:
		"""{state, steps}: where the session's turn is, and the steps of a running one so far."""
		state = cls.status(session_id)
		steps = []
		if state == "running":
			try:
				steps = (cls.read(session_id) or {}).get("steps") or []
			except Exception:
				logger.warning("TurnState.turn could not read the steps", exc_info=True)
		return {"state": state, "steps": steps}

	@classmethod
	def checked(cls, session_id: str, reason: str | None) -> dict:
		"""The turn, for a chat that asked because it may have missed events. Each ask is logged with
		its reason: how often a reconnect finds the turn over, or still running, tells whether events
		go missing during turns often enough to be worth replaying."""
		turn = cls.turn(session_id)
		reason = reason if reason in CHECK_REASONS else "other"
		logger.info(f"turn_status reason={reason} state={turn['state']} session={session_id}")
		return turn

	@classmethod
	def status(cls, session_id: str) -> str:
		"""Where the turn is: "queued", "running" or "idle". A turn whose job died is idle, and what it
		held is freed; one stopped while queued is idle too."""
		try:
			return cls.check(session_id)
		except Exception:
			logger.warning("TurnState.status failed", exc_info=True)
			return "running" if locks.held(locks.session_key(session_id)) else "idle"

	@classmethod
	def check(cls, session_id: str) -> str:
		cache = frappe.cache()
		lock_key = cache.make_key(locks.session_key(session_id))
		found = cache.eval(STATUS, 3, lock_key, *cls.keys(session_id))
		if found[0] == 1:
			return "running"
		if found[0] == 2:
			cls.free(session_id, json.loads(found[1]))
			return "idle"
		record = cls.read(session_id) or {}
		if record.get("state") != "queued" or record.get("cancelled"):
			return "idle"
		if job_gone(record):
			cls.drop_queued(session_id, record.get("ticket"))
			logger.info(f"turn on session {session_id} queued no more: its job is gone")
			return "idle"
		return "queued"

	@staticmethod
	def free(session_id: str, record: dict) -> None:
		"""Release the page locks a dead turn held, each only while it is still that turn's."""
		for key, token in record.get("locks") or []:
			locks.release(key, token)
		since = round(time.time() - record.get("since", time.time()))
		logger.info(
			f"turn on session {session_id} reaped: its job stopped beating ({since}s after it started)"
		)


def job_gone(record: dict) -> bool:
	"""Whether a queued turn's job is neither waiting nor started: it failed before it ran the turn
	(in the job wrapper, or never enqueued after the commit), or a restart lost it. A young record's
	job may not be enqueued yet."""
	if not record.get("job") or time.time() - record.get("since", 0) < QUEUED_GRACE:
		return False
	try:
		from frappe.utils.background_jobs import is_job_enqueued
	except ImportError:  # a frappe without job ids
		return False
	return not is_job_enqueued(record["job"])


def capped(steps: list[dict]) -> list[dict]:
	"""The steps to keep in the record: all but the newest with their text cut to STEP_TEXT_CHARS,
	and the oldest texts dropped while the lot is over RECORD_CHARS."""
	kept = [dict(step) for step in steps]
	for step in kept[:-1]:
		if len(step.get("text") or "") > STEP_TEXT_CHARS:
			step["text"] = step["text"][:STEP_TEXT_CHARS] + "…"
	for step in kept[:-1]:
		if len(json.dumps(kept, default=str)) <= RECORD_CHARS:
			break
		step.pop("text", None)
	if kept and len(json.dumps(kept, default=str)) > RECORD_CHARS:
		kept[-1]["text"] = (kept[-1].get("text") or "")[: RECORD_CHARS // 2]
	return kept


class Heartbeat:
	"""Keeps a running turn's alive key fresh from a daemon thread, so a job that is only slow (an LLM
	call may stall for minutes) is never taken for dead, and one that died stops beating with it.

	Neither the loop nor RQ can do this: the loop is blocked inside that call, and RQ's own job heartbeat
	isn't refreshed during a job by an in-process worker. The thread gets a Redis client and a key, both
	taken here in the job's thread, and touches nothing of frappe.local (not even the logger, whose
	filter reads it). redis-py's connection pool is thread-safe."""

	def __init__(self, session_id: str):
		self.client = frappe.cache()
		self.key = self.client.make_key(TurnState.alive_key(session_id))
		self.stopped = threading.Event()
		self.thread = threading.Thread(target=self.beat, name=f"bob-heartbeat-{session_id}", daemon=True)

	@classmethod
	@best_effort()
	def start(cls, session_id: str) -> "Heartbeat":
		heartbeat = cls(session_id)
		heartbeat.thread.start()
		return heartbeat

	def beat(self) -> None:
		while not self.stopped.wait(HEARTBEAT_EVERY):
			try:
				self.client.set(self.key, 1, ex=HEARTBEAT_TTL)
			except Exception:
				pass  # a missed beat or two is what HEARTBEAT_TTL allows for

	def stop(self) -> None:
		self.stopped.set()
		if self.thread.is_alive():
			self.thread.join(timeout=5)
