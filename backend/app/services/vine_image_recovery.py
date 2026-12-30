from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.image_quality import MAX_IMAGE_BYTES, validate_image_file
from app.models.models import Listing, VineImageRecoveryJob
from app.services.archive_policy import listing_is_archived

MAX_ATTEMPTS = 4


def mark_listing_image_recovery_attention(db: Session, job: VineImageRecoveryJob, reason: str) -> None:
    """Leave a durable, operator-visible reason when bounded recovery ends."""
    if not job.listing_id:
        return
    listing = db.execute(select(Listing).where(
        Listing.id == job.listing_id,
        Listing.user_id == job.user_id,
        Listing.source_type == "amazon_vine",
    )).scalar_one_or_none()
    if listing is None or listing_is_archived(listing) or listing.sold_at is not None or int(listing.quantity or 0) <= 0:
        return
    if str(getattr(listing.status, "value", listing.status) or "").lower() in {"published", "posted", "archived", "sold"}:
        return
    clean_reason = " ".join(str(reason or "Image recovery needs operator review").split())[:500]
    listing.processing_state = "needs_attention"
    listing.processing_stage = "image_enrichment"
    listing.processing_error_stage = "image_enrichment"
    listing.processing_next_retry_at = None
    listing.processing_blocking_reason = f"Vine image recovery needs operator attention: {clean_reason}"
    listing.processing_last_error = clean_reason
    db.add(listing)


def enqueue_recovery(
    db: Session, *, user_id: int, asin: str | None, title_hint: str | None = None,
    listing_id: int | None = None, explicit_retry: bool = False,
) -> VineImageRecoveryJob:
    asin = str(asin or "").strip().upper() or None
    if asin and (len(asin) != 10 or not asin.isalnum()):
        raise ValueError("ASIN must be a valid 10-character identifier when supplied")
    if not asin and (not listing_id or not str(title_hint or "").strip()):
        raise ValueError("title and listing are required for ASIN-free image recovery")
    from sqlalchemy import and_

    if listing_id is not None:
        identity_filter = and_(
            VineImageRecoveryJob.user_id == user_id,
            VineImageRecoveryJob.listing_id == listing_id,
            VineImageRecoveryJob.asin == asin if asin else VineImageRecoveryJob.asin.is_(None),
        )
        job = db.execute(select(VineImageRecoveryJob).where(identity_filter).order_by(VineImageRecoveryJob.id.desc())).scalars().first()
        # Adopt one legacy ASIN-only request when it has not yet been bound to
        # another listing. New jobs are always idempotent per listing.
        if job is None and asin:
            job = db.execute(select(VineImageRecoveryJob).where(
                VineImageRecoveryJob.user_id == user_id,
                VineImageRecoveryJob.asin == asin,
                VineImageRecoveryJob.listing_id.is_(None),
            ).order_by(VineImageRecoveryJob.id.desc())).scalars().first()
            if job is not None:
                job.listing_id = listing_id
    else:
        identity_filter = and_(
            VineImageRecoveryJob.user_id == user_id,
            VineImageRecoveryJob.asin == asin if asin else VineImageRecoveryJob.asin.is_(None),
            VineImageRecoveryJob.listing_id.is_(None),
        )
        job = db.execute(select(VineImageRecoveryJob).where(identity_filter).order_by(VineImageRecoveryJob.id.desc())).scalars().first()

    if job is None:
        insert = pg_insert if db.bind and db.bind.dialect.name == "postgresql" else sqlite_insert
        values = dict(
            user_id=user_id, asin=asin, title_hint=title_hint, listing_id=listing_id,
            status="pending", attempts=0,
            page_evidence_json={"reason": "fast_lookup_has_no_confirmed_usable_gallery", "rights": "unverified", "identity_mode": "product_name_first"},
        )
        if listing_id is not None:
            if asin:
                index_elements = ["user_id", "asin", "listing_id"]
                index_where = and_(VineImageRecoveryJob.asin.is_not(None), VineImageRecoveryJob.listing_id.is_not(None))
            else:
                index_elements = ["user_id", "listing_id"]
                index_where = VineImageRecoveryJob.asin.is_(None) & VineImageRecoveryJob.listing_id.is_not(None)
        elif asin:
            index_elements = ["user_id", "asin"]
            index_where = VineImageRecoveryJob.asin.is_not(None) & VineImageRecoveryJob.listing_id.is_(None)
        else:
            index_elements = None
            index_where = None
        if index_elements:
            db.execute(insert(VineImageRecoveryJob).values(**values).on_conflict_do_nothing(
                index_elements=index_elements, index_where=index_where,
            ))
            db.flush()
            job = db.execute(select(VineImageRecoveryJob).where(identity_filter).order_by(VineImageRecoveryJob.id.desc())).scalars().first()
        else:
            job = VineImageRecoveryJob(**values)
            db.add(job)
            db.flush()
    if job is None:
        raise RuntimeError("Unable to create or retrieve the Vine image recovery job")
    if title_hint and not job.title_hint:
        job.title_hint = title_hint
    if explicit_retry and job.status in {"failed", "unavailable", "manual_review_required", "review_required"}:
        # A scheduled reconciliation must never recycle permanent review rows.
        # A deliberate operator retry starts a new bounded attempt series while
        # retaining the previous outcome and candidates in the job evidence.
        prior_attempts = int(job.attempts or 0)
        evidence = job.page_evidence_json if isinstance(job.page_evidence_json, dict) else {}
        history = list(evidence.get("operator_retry_history") or [])
        history.append({
            "requested_at": datetime.utcnow().isoformat(),
            "prior_status": job.status,
            "prior_attempts": prior_attempts,
            "prior_error": str(job.last_error or "")[:500],
            "reason": "operator_selected_image_recovery_retry",
        })
        evidence["operator_retry_history"] = history[-20:]
        job.page_evidence_json = evidence
        job.status = "pending"
        job.attempts = 0
        job.next_attempt_at = datetime.utcnow()
        job.last_error = f"Operator requested a new bounded recovery attempt after {history[-1]['prior_status']} ({prior_attempts} prior attempts)."
    elif job.status in {"failed", "unavailable"} and job.attempts < MAX_ATTEMPTS:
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
    if "requested_asin" in evidence:
        raw_requested_asin = evidence.get("requested_asin")
    else:
        raw_requested_asin = evidence.get("listing_asin") or evidence.get("asin") or metadata.get("asin")
    requested_asin = str(raw_requested_asin or "").strip().upper() or None
    page_asin = str(
        evidence.get("page_asin")
        or gallery_evidence.get("page_asin")
        or evidence.get("source_page_asin")
        or evidence.get("source_asin")
        or metadata.get("source_page_asin")
        or ""
    ).strip().upper() or None
    expected_asin = str(job.asin or "").strip().upper() or None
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
    title_verified = "title" in identity_state.lower() and (
        evidence.get("identity_check", {}).get("matched") is True
        if isinstance(evidence.get("identity_check"), dict) else False
    )
    requested_matches = requested_asin == expected_asin if expected_asin else bool(title_verified and page_asin)
    page_mismatch = bool(expected_asin and page_asin and page_asin != expected_asin)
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


def inspect_candidate_file(candidate: dict, image) -> dict:
    """Read-only validation of the persistent file before review attachment.

    Candidate JSON and Image rows can outlive a removed, corrupt, or mismatched
    file. Resolve both references beneath PosterPro's configured media root;
    never accept a path outside that root or let the UI attach a stale path.
    """
    path, path_matches_image = resolve_candidate_path(candidate, image)
    if not path or not path_matches_image or not path.is_file():
        return {"available": False, "valid_image": False, "hash_matches": False, "reason": "candidate_file_missing_or_outside_storage"}

    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            return {"available": False, "valid_image": False, "hash_matches": False, "reason": "candidate_file_exceeds_image_limit"}
        hasher = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(64 * 1024), b""):
                hasher.update(block)
        digest = hasher.hexdigest()
    except OSError:
        return {"available": False, "valid_image": False, "hash_matches": False, "reason": "candidate_file_unreadable"}

    metadata = image.image_metadata if image and isinstance(image.image_metadata, dict) else {}
    evidence = candidate.get("identity_evidence") if isinstance(candidate.get("identity_evidence"), dict) else {}
    quality_evidence = evidence.get("quality_evidence") if isinstance(evidence.get("quality_evidence"), dict) else {}
    expected_hashes = {
        str(value).strip().lower()
        for value in (candidate.get("sha256"), quality_evidence.get("sha256"), metadata.get("sha256"))
        if value
    }
    hash_matches = not expected_hashes or expected_hashes == {digest}
    quality = validate_image_file(str(path), source_url=str(candidate.get("source_url") or getattr(image, "source_url", "") or ""))
    valid_image = quality.get("verdict") not in {"unreachable", "decode_failed", "confirmed_placeholder", "suspected_placeholder"}
    return {
        "available": True,
        "valid_image": valid_image,
        "hash_matches": hash_matches,
        "sha256": digest,
        "quality_verdict": quality.get("verdict"),
        "quality_reasons": quality.get("reasons") or [],
        "reason": None if valid_image and hash_matches else "candidate_file_hash_or_image_validation_failed",
    }


def resolve_candidate_path(candidate: dict, image) -> tuple[Path | None, bool]:
    configured_root = Path(settings.storage_root)
    root = configured_root if configured_root.is_absolute() else (Path(__file__).resolve().parents[2] / configured_root).resolve()
    root = root.resolve()

    def resolve(raw_value: object) -> Path | None:
        raw = str(raw_value or "").strip()
        if not raw:
            return None
        if raw.startswith("/media/"):
            path = root / unquote(raw.removeprefix("/media/"))
        else:
            path = Path(unquote(raw))
            if not path.is_absolute():
                path = root / path
        try:
            resolved = path.resolve(strict=False)
            resolved.relative_to(root)
            return resolved
        except (OSError, ValueError):
            return None

    image_path = resolve(getattr(image, "local_path", None)) if image else None
    candidate_path = resolve(candidate.get("storage_path"))
    path = candidate_path or image_path
    same_file = not (candidate_path and image_path) or candidate_path == image_path
    return path, bool(path and same_file)


def candidate_file_exists(candidate: dict, image) -> bool:
    path, path_matches_image = resolve_candidate_path(candidate, image)
    return bool(path and path_matches_image and path.is_file())
