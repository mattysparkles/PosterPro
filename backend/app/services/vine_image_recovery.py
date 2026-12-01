from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.models import VineImageRecoveryJob

MAX_ATTEMPTS = 4


def enqueue_recovery(db: Session, *, user_id: int, asin: str, title_hint: str | None = None, listing_id: int | None = None) -> VineImageRecoveryJob:
    asin = str(asin or "").strip().upper()
    if len(asin) != 10 or not asin.isalnum():
        raise ValueError("valid ASIN required")
    insert = pg_insert if db.bind and db.bind.dialect.name == "postgresql" else sqlite_insert
    statement = insert(VineImageRecoveryJob).values(
        user_id=user_id, asin=asin, title_hint=title_hint, listing_id=listing_id,
        status="pending", attempts=0,
        page_evidence_json={"reason": "fast_lookup_has_no_confirmed_usable_gallery", "rights": "unverified"},
    ).on_conflict_do_nothing(index_elements=["user_id", "asin"])
    db.execute(statement)
    db.flush()
    job = db.execute(select(VineImageRecoveryJob).where(VineImageRecoveryJob.user_id == user_id, VineImageRecoveryJob.asin == asin)).scalar_one()
    if listing_id and not job.listing_id:
        job.listing_id = listing_id
    if title_hint and not job.title_hint:
        job.title_hint = title_hint
    if job.status in {"failed", "unavailable"} and job.attempts < MAX_ATTEMPTS:
        job.status = "pending"
        job.next_attempt_at = datetime.utcnow() + timedelta(minutes=10)
    return job


def serialize_job(job: VineImageRecoveryJob) -> dict:
    return {
        "id": job.id, "asin": job.asin, "listing_id": job.listing_id,
        "title_hint": job.title_hint, "status": job.status, "attempts": job.attempts,
        "last_error": job.last_error, "created_at": job.created_at,
        "candidates": job.candidates_json or [], "page_evidence": job.page_evidence_json or {},
    }


def candidate_media_identity(job: VineImageRecoveryJob, candidate: dict, image) -> dict:
    """Validate the candidate's own acquisition evidence, not a reused Image row.

    Image records are deduplicated by source URL and content path. Their legacy
    ``metadata.asin`` can therefore belong to the first listing that used the
    same bytes. The durable recovery candidate carries the evidence for this
    particular request and is the source of truth for its ASIN association.
    """
    metadata = image.image_metadata if image and isinstance(image.image_metadata, dict) else {}
    candidate_evidence = candidate.get("identity_evidence") if isinstance(candidate.get("identity_evidence"), dict) else {}
    stored_evidence = metadata.get("identity_evidence") if isinstance(metadata.get("identity_evidence"), dict) else {}
    evidence = candidate_evidence or stored_evidence
    gallery_evidence = evidence.get("gallery_source_evidence") if isinstance(evidence.get("gallery_source_evidence"), dict) else {}
    requested_asin = str(
        evidence.get("requested_asin")
        or metadata.get("asin")
        or ""
    ).strip().upper() or None
    page_asin = str(
        evidence.get("page_asin")
        or gallery_evidence.get("page_asin")
        or metadata.get("source_page_asin")
        or ""
    ).strip().upper() or None
    expected_asin = str(job.asin or "").strip().upper()
    stored_asin = str(metadata.get("asin") or "").strip().upper()
    identity_state = str(
        candidate.get("identity_state")
        or evidence.get("identity_state")
        or metadata.get("identity_state")
        or ("asin_verified_variant_unverified" if stored_asin == expected_asin else "identity_unverified")
    )
    candidate_url = str(
        candidate.get("source_url")
        or evidence.get("source_url")
        or gallery_evidence.get("source_url")
        or ""
    ).strip()
    image_url = str(getattr(image, "source_url", "") or "").strip()
    source_url_matches = not candidate_url or not image_url or candidate_url == image_url
    quality_evidence = evidence.get("quality_evidence") if isinstance(evidence.get("quality_evidence"), dict) else {}
    candidate_hash = str(candidate.get("sha256") or quality_evidence.get("sha256") or "").lower()
    media_hash = str(metadata.get("sha256") or "").lower()
    content_hash_matches = not candidate_hash or not media_hash or candidate_hash == media_hash
    requested_matches = requested_asin == expected_asin
    page_mismatch = bool(page_asin and page_asin != expected_asin)
    # A title-only identity path is allowed into the operator's pending-reference
    # review, but is never represented as ASIN verified. A contradictory page
    # ASIN without that explicit title-review state is not attachable.
    explicit_page_conflict = page_mismatch and "title" not in identity_state.lower()
    available = image is not None
    return {
        "available": available,
        "requested_asin": requested_asin,
        "page_asin": page_asin,
        "stored_media_asin": stored_asin or None,
        "identity_state": identity_state,
        "identity_method": evidence.get("identity_method") or metadata.get("identity_method"),
        "matches_requested_asin": requested_matches,
        "page_asin_mismatch": page_mismatch,
        "source_url_matches": source_url_matches,
        "content_hash_matches": content_hash_matches,
        "attachable_for_review": bool(
            available and requested_matches and source_url_matches
            and content_hash_matches and not explicit_page_conflict
        ),
    }
