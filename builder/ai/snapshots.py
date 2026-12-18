"""Pre-turn page snapshots for reverting an AI turn.

Reuses Builder's generic Builder Snapshot system, tagged snapshot_type="AI". State is
captured synchronously at request time (reliably pre-turn, before the worker or any
streaming touches the canvas); the snapshot doc is created ONLY when a turn actually
mutates the page — so no-op, clarify, and plan turns leave nothing behind.
"""

import frappe

from builder.builder.doctype.builder_snapshot.builder_snapshot import create_snapshot, prune_snapshots
from builder.builder.page_versions import pin_page_version_data

logger = frappe.logger("builder.ai.snapshots")

# How many auto "AI" snapshots to keep per page. Independent of Publish/Manual snapshots.
KEEP_AI_SNAPSHOTS = 10
# An outside agent's writes to a page share one snapshot (builder.mcp).
AGENT_SNAPSHOT_TYPE = "Agent"
# Restoring one undoes AI edits in the draft, and does not publish the page.
REVERT_SNAPSHOT_TYPES = ("AI", AGENT_SNAPSHOT_TYPE)


def save_revert_snapshot(
	page_id: str | None, state: dict | None, label: str = "Before AI edit", snapshot_type: str = "AI"
) -> str | None:
	"""Persist a captured pre-turn `state` as a snapshot of `snapshot_type` and prune old ones of that type.

	Returns the snapshot name, or None if there was nothing to save. A snapshot failure
	never blocks the turn — the change is already applied; revert just won't be offered."""
	if not page_id or not state:
		return None
	try:
		name = create_snapshot("Builder Page", page_id, pin_page_version_data(state), label, snapshot_type)
		prune_snapshots("Builder Page", page_id, keep=KEEP_AI_SNAPSHOTS, snapshot_type=snapshot_type)
		return name
	except Exception:
		logger.warning("Failed to save AI revert snapshot", exc_info=True)
		return None
