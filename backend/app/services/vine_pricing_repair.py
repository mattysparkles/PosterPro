"""Idempotent source-wide Vine pricing and blocker repair.

The operator has explicitly authorized valid current Amazon prices and
positive Vine ETV as default asking prices. This module assigns those prices,
clears obsolete price-only blockers, never approves a listing, and never
publishes it.
"""
from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
import math
import re

from sqlalchemy import Text, cast, not_, or_
from sqlalchemy.orm import Session

from app.models.models import Listing, ListingStatus
from app.services.canonical_readiness import canonical_listing_readiness, resolve_authoritative_listing_price


_PRICE_REVIEW_BLOCKERS = (
    "valid positive listing price",
    "evidence-backed pricing research",
    "unsupported estimate",
    "pricing_evidence_missing",
    "pricing_provenance_missing",
    "price is missing",
    "price_missing",
    "set a selling price",
    "no default price was substituted",
)


def _is_price_blocker(value: object) -> bool:
    text = str(value or "").lower()
    return any(marker in text for marker in _PRICE_REVIEW_BLOCKERS)


def _stored_pricing_blockers(listing: Listing) -> list[str]:
    found: list[str] = []
    summary = getattr(listing, "readiness_summary", None)
    if isinstance(summary, dict):
        found.extend(str(value) for value in summary.get("blockers") or [] if _is_price_blocker(value))
    if _is_price_blocker(getattr(listing, "processing_blocking_reason", None)):
        found.append(str(listing.processing_blocking_reason))
    if _is_price_blocker(getattr(listing, "processing_last_error", None)):
        found.append(str(listing.processing_last_error))
    marketplace_data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
    preflight = marketplace_data.get("marketplace_preflight") if isinstance(marketplace_data.get("marketplace_preflight"), dict) else {}
    by_market = preflight.get("by_marketplace") if isinstance(preflight.get("by_marketplace"), dict) else {}
    for row in by_market.values():
        if not isinstance(row, dict):
            continue
        for key in ("blockers", "execution_blockers", "preparation_blockers"):
            for issue in row.get(key) or []:
                if _is_price_blocker(issue.get("message") if isinstance(issue, dict) else issue) or (
                    isinstance(issue, dict) and str(issue.get("code") or "").upper() in {
                        "PRICING_EVIDENCE_MISSING", "PRICING_PROVENANCE_MISSING",
                    }
                ):
                    found.append(str(issue.get("message") or issue.get("code") or "pricing blocker") if isinstance(issue, dict) else str(issue))
        found.extend(str(message) for message in row.get("blocker_messages") or [] if _is_price_blocker(message))
        if str(row.get("top_blocker_code") or "").upper() in {"PRICING_EVIDENCE_MISSING", "PRICING_PROVENANCE_MISSING"}:
            found.append(str(row.get("top_blocker_message") or row.get("top_blocker_code")))
    return found


def _vine_source_default(listing: Listing) -> tuple[float | None, str | None, dict]:
    """Return an exact matched Amazon offer, otherwise positive Vine ETV."""
    source = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
    facts = source.get("amazon_product_facts") if isinstance(source.get("amazon_product_facts"), dict) else {}
    asin = str(source.get("asin") or "").strip().upper()
    matched = str(source.get("amazon_match_asin") or "").strip().upper()
    status = str(source.get("amazon_match_status") or "matched").strip().lower()
    try:
        amount = float(facts.get("current_price"))
        retrieved = datetime.fromisoformat(str(source.get("amazon_price_retrieved_at") or "").replace("Z", "+00:00"))
        if retrieved.tzinfo is None:
            retrieved = retrieved.replace(tzinfo=UTC)
        price_is_fresh = (datetime.now(UTC) - retrieved).total_seconds() <= 86400
    except (TypeError, ValueError, OverflowError):
        amount = 0
        price_is_fresh = False
    if (
        math.isfinite(amount) and amount > 0 and price_is_fresh and asin and matched == asin
        and status not in {"manual_review_needed", "mismatch", "not_found"}
        and facts.get("price_source") == "asin_product_offer_widget_v2"
    ):
        return round(amount, 2), "amazon_current_price", source
    etv_record = source.get("vine_imported_etv") if isinstance(source.get("vine_imported_etv"), dict) else {}
    etv = source.get("estimated_tax_value", etv_record.get("amount"))
    try:
        etv_amount = float(etv)
    except (TypeError, ValueError, OverflowError):
        etv_amount = 0
    if math.isfinite(etv_amount) and etv_amount > 0:
        return round(etv_amount, 2), "vine_etv_fallback", source
    return None, None, source


def _operator_owned_price(listing: Listing, analysis: dict) -> bool:
    source = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
    recovery = source.get("recovery") if isinstance(source.get("recovery"), dict) else {}
    locked = set(recovery.get("operator_locked_fields") or [])
    field_provenance = recovery.get("field_provenance") if isinstance(recovery.get("field_provenance"), dict) else {}
    provenance = str(analysis.get("provenance") or "").strip().lower()
    market = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
    return bool(
        {"listing_price", "price"} & locked
        or str(field_provenance.get("listing_price") or "").lower() in {"human_operator", "operator", "manual"}
        or provenance in {"manual", "operator", "operator_override", "operator_manual", "operator_set"}
        or market.get("manual_price_override")
        or source.get("operator_approved_price_at")
        or source.get("operator_price_set_at")
    )


def repair_verified_vine_price_readiness(db: Session, *, apply: bool = False, listing_id: int | None = None) -> dict:
    """Apply accepted source prices and clear obsolete price-only blockers.

    A manual price remains authoritative. Otherwise the exact fresh Amazon
    offer wins, followed by positive imported ETV. Other content/category and
    destination blockers remain intact; this function never approves or
    publishes a listing.
    """
    query = db.query(Listing).filter(
        Listing.source_type == "amazon_vine",
        Listing.sold_at.is_(None),
        Listing.quantity > 0,
        Listing.status.notin_([ListingStatus.archived, ListingStatus.rejected]),
        or_(Listing.custom_labels.is_(None), not_(cast(Listing.custom_labels, Text).ilike("%archived_vine%"))),
        or_(Listing.custom_labels.is_(None), not_(cast(Listing.custom_labels, Text).ilike("%archived_sold%"))),
        or_(Listing.custom_labels.is_(None), not_(cast(Listing.custom_labels, Text).ilike("%archived_ebay%"))),
    )
    if listing_id is not None:
        query = query.filter(Listing.id == int(listing_id))
    rows = query.all()
    changed_ids: list[int] = []
    newly_review: list[int] = []
    before_price_blocked = 0
    after_price_blocked = 0
    missing_price = 0
    positive_price = 0
    assigned_source_price = 0
    remaining_nonprice: Counter[str] = Counter()

    for listing in rows:
        original_price = getattr(listing, "listing_price", None)
        marketplace_data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
        analysis = marketplace_data.get("pricing_analysis") if isinstance(marketplace_data.get("pricing_analysis"), dict) else {}
        source_price, source_name, _ = _vine_source_default(listing)
        operator_owned = _operator_owned_price(listing, analysis)
        if source_price is not None and not operator_owned:
            listing.listing_price = source_price
            listing.suggested_price = source_price
            listing.buy_it_now_price = source_price
            analysis = {
                **analysis, "listing_price": source_price, "current_price": source_price,
                "price_source": source_name, "provenance": source_name,
                "needs_price_research": False, "price_retrieved_at": datetime.now(UTC).isoformat(),
            }
            if source_name == "amazon_current_price":
                analysis["amazon_current_price"] = source_price
            else:
                analysis["vine_etv_fallback"] = source_price
            listing.marketplace_data = {**marketplace_data, "pricing_analysis": analysis}
            assigned_source_price += int(listing.listing_price != original_price)
        try:
            positive = listing.listing_price is not None and float(listing.listing_price) > 0
        except (TypeError, ValueError, OverflowError):
            positive = False
        valid_price = resolve_authoritative_listing_price(listing) is not None
        positive_price += int(positive)
        missing_price += int(not positive)

        before = canonical_listing_readiness(listing)
        stored_price_blockers_before = _stored_pricing_blockers(listing)
        before_blockers = list(before.get("blocking_reasons") or []) + stored_price_blockers_before
        if any(_is_price_blocker(value) for value in before_blockers):
            before_price_blocked += 1

        changed = getattr(listing, "listing_price", None) != original_price
        summary = getattr(listing, "readiness_summary", None)
        if isinstance(summary, dict) and valid_price:
            old = list(summary.get("blockers") or [])
            new = [value for value in old if not _is_price_blocker(value)]
            if new != old:
                listing.readiness_summary = {**summary, "blockers": new}
                changed = True

        marketplace_data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
        preflight = marketplace_data.get("marketplace_preflight") if isinstance(marketplace_data.get("marketplace_preflight"), dict) else {}
        by_market = dict(preflight.get("by_marketplace") or {}) if isinstance(preflight.get("by_marketplace"), dict) else {}
        cache_changed = False
        for destination, row in by_market.items():
            if not isinstance(row, dict):
                continue
            revised = dict(row)
            row_changed = False
            for key in ("blockers", "execution_blockers", "preparation_blockers"):
                old = list(revised.get(key) or [])
                new = [issue for issue in old if not (valid_price and (
                    _is_price_blocker(issue.get("message") if isinstance(issue, dict) else issue)
                    or (isinstance(issue, dict) and str(issue.get("code") or "").upper() in {
                        "PRICING_EVIDENCE_MISSING", "PRICING_PROVENANCE_MISSING",
                    })
                ))]
                if new != old:
                    revised[key] = new
                    cache_changed = row_changed = True
            old_codes = list(revised.get("blocker_codes") or [])
            new_codes = [code for code in old_codes if not (valid_price and str(code).upper() in {
                "EBAY_PRICE_MISSING", "PRICE_MISSING", "PRICING_EVIDENCE_MISSING", "PRICING_PROVENANCE_MISSING",
            })]
            if new_codes != old_codes:
                revised["blocker_codes"] = new_codes
                cache_changed = row_changed = True
            old_messages = list(revised.get("blocker_messages") or [])
            new_messages = [message for message in old_messages if not (valid_price and _is_price_blocker(message))]
            if new_messages != old_messages:
                revised["blocker_messages"] = new_messages
                cache_changed = row_changed = True
            if valid_price and (str(revised.get("top_blocker_code") or "").upper() in {
                "EBAY_PRICE_MISSING", "PRICE_MISSING", "PRICING_EVIDENCE_MISSING", "PRICING_PROVENANCE_MISSING",
            } or _is_price_blocker(revised.get("top_blocker_message"))):
                remaining = next((item for key in ("blockers", "execution_blockers", "preparation_blockers") for item in revised.get(key) or []), None)
                revised["top_blocker_code"] = remaining.get("code") if isinstance(remaining, dict) else None
                revised["top_blocker_message"] = (remaining.get("message") or remaining.get("code")) if isinstance(remaining, dict) else (str(remaining) if remaining else None)
                cache_changed = row_changed = True
            if row_changed:
                # This cache is recalculated only for Vine's newly accepted
                # price policy; PRICE_MISSING remains a real publish blocker.
                revised["vine_pricing_policy_recomputed_at"] = datetime.now(UTC).isoformat()
                if not any(revised.get(key) for key in ("blockers", "execution_blockers", "preparation_blockers")) and valid_price:
                    revised["status"] = "needs_review"
                revised["stale"] = True
                revised["stale_reason"] = "vine_source_price_reassigned_requires_fresh_destination_preflight"
                by_market[destination] = revised
        if cache_changed:
            listing.marketplace_data = {
                **marketplace_data,
                "marketplace_preflight": {**preflight, "by_marketplace": by_market},
            }
            changed = True

        old_processing_reason = str(getattr(listing, "processing_blocking_reason", None) or "").strip()
        if old_processing_reason:
            reason_parts = [part.strip() for part in re.split(r"[;\n|]+", old_processing_reason) if part.strip()]
            kept_parts = [part for part in reason_parts if not (valid_price and _is_price_blocker(part))]
            if len(kept_parts) != len(reason_parts):
                listing.processing_blocking_reason = "; ".join(kept_parts) or None
                if not kept_parts:
                    listing.processing_last_error = None
                    listing.processing_error_stage = None
                changed = True
        old_last_error = str(getattr(listing, "processing_last_error", None) or "").strip()
        if old_last_error:
            error_parts = [part.strip() for part in re.split(r"[;\n|]+", old_last_error) if part.strip()]
            kept_errors = [part for part in error_parts if not (valid_price and _is_price_blocker(part))]
            if len(kept_errors) != len(error_parts):
                listing.processing_last_error = "; ".join(kept_errors) or None
                if not kept_errors and not str(getattr(listing, "processing_blocking_reason", None) or "").strip():
                    listing.processing_error_stage = None
                changed = True

        after = canonical_listing_readiness(listing)
        after_blockers = list(after.get("blocking_reasons") or [])
        after_prices = [value for value in after_blockers if _is_price_blocker(value)] + _stored_pricing_blockers(listing)
        if after_prices:
            after_price_blocked += 1
        for value in after_blockers:
            if not _is_price_blocker(value):
                remaining_nonprice[str(value)] += 1

        lifecycle = str(getattr(getattr(listing, "status", None), "value", getattr(listing, "status", "")) or "").lower()
        if (
            after.get("queue") == "NEEDS_REVIEW"
            and not after_prices
            and not after.get("remote_live")
            and lifecycle not in {"ready", "posted", "published", "archived", "sold"}
        ):
            if stored_price_blockers_before:
                newly_review.append(int(listing.id))
            if not listing.needs_review:
                listing.needs_review = True
                changed = True
            if str(listing.processing_state or "").lower() in {"needs_attention", "retry"} and not after_blockers:
                listing.processing_state = "complete"
                listing.processing_stage = "quality_gate"
                changed = True

        # Refuse any accidental mutation of the commercial amount.
        if getattr(listing, "listing_price", None) != original_price:
            changed = True
        if changed:
            changed_ids.append(int(listing.id))
            if apply:
                db.add(listing)

    if apply and changed_ids:
        db.commit()
    else:
        db.rollback()

    return {
        "mode": "applied" if apply else "dry_run",
        "vine_records_scanned": len(rows),
        "price_blocked_before": before_price_blocked,
        "price_blocked_after": after_price_blocked,
        "positive_existing_prices": positive_price,
        "source_prices_assigned": assigned_source_price,
        "missing_or_nonpositive_prices": missing_price,
        "newly_accessible_needs_review": len(newly_review),
        "changed_records": len(changed_ids) if apply else 0,
        "would_change_records": len(changed_ids) if not apply else 0,
        "newly_review_listing_ids": newly_review if apply else [],
        "remaining_nonprice_blockers": dict(remaining_nonprice.most_common()),
    }
