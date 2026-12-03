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
        or evidence.get("listing_asin")
        or evidence.get("asin")
        or metadata.get("asin")
        or ""
    ).strip().upper() or None
    page_asin = str(
        evidence.get("page_asin")
        or gallery_evidence.get("page_asin")
        or evidence.get("source_page_asin")
        or evidence.get("source_asin")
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
