"""Shared rules for excluding retained or sold inventory from active work."""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, cast, not_, or_
from sqlalchemy import Text


ARCHIVE_LABELS = frozenset({"archived_vine", "archived_sold", "archived_ebay"})
ARCHIVE_STATE_VALUES = frozenset({
    "archived", "unpublished", "remote_state_unknown", "partially_unpublished",
    "unpublishing", "archive_failed",
})
TERMINAL_ARCHIVE_STATE_VALUES = frozenset({"archived", "unpublished"})


def archive_exclusion_clause(listing_model):
    """SQL predicate excluding every persisted archive label/state."""
    labels = cast(listing_model.custom_labels, Text)
    label_clauses = [
        or_(listing_model.custom_labels.is_(None), not_(labels.ilike(f"%{label}%")))
        for label in ARCHIVE_LABELS
    ]
    state = listing_model.marketplace_data["archive_state"]["status"].as_string()
    return and_(*label_clauses, or_(state.is_(None), not_(state.in_(tuple(ARCHIVE_STATE_VALUES)))))


def listing_is_archived(listing: Any) -> bool:
    """Return whether a row has an archive lifecycle marker in any supported field."""
    status = str(getattr(getattr(listing, "status", None), "value", getattr(listing, "status", "")) or "").strip().casefold()
    if status == "archived":
        return True
    labels = {str(label).strip().casefold() for label in (getattr(listing, "custom_labels", None) or [])}
    if labels.intersection(ARCHIVE_LABELS):
        return True
    data = getattr(listing, "marketplace_data", None)
    archive_state = data.get("archive_state") if isinstance(data, dict) else None
    state = str(archive_state.get("status") or "").strip().casefold() if isinstance(archive_state, dict) else ""
    return state in ARCHIVE_STATE_VALUES


def listing_is_active_sellable(listing: Any) -> bool:
    """Python-side guard for workflows that already loaded a listing row."""
    if listing_is_archived(listing):
        return False
    status = str(getattr(getattr(listing, "status", None), "value", getattr(listing, "status", "")) or "").strip().casefold()
    return (
        status not in {"sold", "rejected"}
        and getattr(listing, "sold_at", None) is None
        and int(getattr(listing, "quantity", 1) or 0) > 0
    )
