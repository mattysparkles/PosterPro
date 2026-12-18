from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import (
    VineImportActionRequest,
    VineImportBatchResponse,
    VineImportItemResponse,
    VineImportItemUpdateRequest,
)
from app.core.auth import ensure_user_owns_resource, ensure_vine_access, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.models import Image, Listing, PricingResearchJob, VineImageRecoveryJob, VineImportBatch, VineImportItem, User
from app.services.process_notifications import create_process_notification
from app.services.vine_import_service import VineImportService
from app.services.vine_image_recovery import candidate_file_exists, candidate_media_identity, inspect_candidate_file, serialize_job
from app.services.preflight_queue import invalidate_marketplace_preflight, queue_listing_marketplace_preflight
from app.workers.tasks import build_vine_batch_drafts_task, recover_vine_pricing_task, repair_recent_vine_images_task

router = APIRouter(prefix="/imports/vine", tags=["vine-imports"])
service = VineImportService()
logger = logging.getLogger(__name__)


def _positive_amount(value):
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return amount > 0 and amount < float("inf")


@router.get("/pricing-recovery")
def vine_pricing_recovery_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Current production-scoped Vine price evidence and durable recovery jobs."""
    ensure_vine_access(current_user)
    rows = db.execute(select(Listing).where(Listing.user_id == current_user.id, Listing.source_type == "amazon_vine")).scalars().all()
    counts = {
        "active_vine_listings": 0,
        "positive_asking_price": 0,
        "operator_or_import_approved_ask": 0,
        "suggested_price": 0,
        "amazon_reference_price": 0,
        "imported_etv": 0,
        "no_usable_price_evidence": 0,
        "stale_research": 0,
    }
    for listing in rows:
        labels = listing.custom_labels if isinstance(listing.custom_labels, list) else []
        if listing.sold_at or (listing.quantity is not None and listing.quantity <= 0) or str(getattr(listing.status, "value", listing.status)).lower() in {"archived", "rejected", "sold", "deleted"} or any(str(label).lower() in {"archived_vine", "archived_sold", "sold", "deleted"} for label in labels):
            continue
        counts["active_vine_listings"] += 1
        source = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
        imported = source.get("vine_imported_listing_price") if isinstance(source.get("vine_imported_listing_price"), dict) else {}
        etv = source.get("vine_imported_etv") if isinstance(source.get("vine_imported_etv"), dict) else {}
        facts = source.get("amazon_product_facts") if isinstance(source.get("amazon_product_facts"), dict) else {}
        market = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
        analysis = market.get("pricing_analysis") if isinstance(market.get("pricing_analysis"), dict) else {}
        ask = _positive_amount(listing.listing_price)
        suggested = _positive_amount(listing.suggested_price)
        counts["positive_asking_price"] += int(ask)
        counts["suggested_price"] += int(suggested)
        explicit = _positive_amount(imported.get("amount")) and imported.get("source_field") in {"Listing Price", "Approved Listing Price"} and round(float(imported.get("amount")), 2) == round(float(listing.listing_price or 0), 2)
        recovery = source.get("recovery") if isinstance(source.get("recovery"), dict) else {}
        locked = recovery.get("operator_locked_fields") if isinstance(recovery.get("operator_locked_fields"), list) else []
        provenance = str(analysis.get("provenance") or analysis.get("price_source") or "").lower()
        operator_owned = "listing_price" in locked or provenance in {"operator", "manual"} or bool(source.get("operator_approved_price_at"))
        counts["operator_or_import_approved_ask"] += int(bool(ask and (explicit or operator_owned)))
        counts["amazon_reference_price"] += int(_positive_amount(facts.get("current_price") or facts.get("retail_price") or facts.get("list_price")))
        counts["imported_etv"] += int(_positive_amount(source.get("estimated_tax_value") or etv.get("amount")))
        if not (ask or suggested or _positive_amount(facts.get("current_price") or facts.get("retail_price") or facts.get("list_price"))):
            counts["no_usable_price_evidence"] += 1
        if analysis.get("stale") is True:
            counts["stale_research"] += 1
    jobs = db.execute(select(PricingResearchJob).where(PricingResearchJob.user_id == current_user.id, PricingResearchJob.status.like("AUTO_%"))).scalars().all()
    job_counts = {key: sum(1 for job in jobs if job.status == key) for key in ("AUTO_QUEUED", "AUTO_PROCESSING", "AUTO_COMPLETED", "AUTO_BLOCKED", "AUTO_FAILED")}
    return {"counts": counts, "recovery_jobs": job_counts, "research_scope": "read-only eBay active asking comparisons; these are not sold evidence and do not change listing prices"}


@router.post("/pricing-recovery/run")
def run_vine_pricing_recovery(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    job = recover_vine_pricing_task.delay(int(current_user.id), 5, False)
    return {"status": "queued", "task_id": str(job.id), "batch_limit": 5, "scope": "read-only evidence research; no asking price or approval is changed"}


@router.get("/image-recovery-jobs")
def list_vine_image_recovery_jobs(
    status: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    query = select(VineImageRecoveryJob).where(VineImageRecoveryJob.user_id == current_user.id)
    if status:
        query = query.where(VineImageRecoveryJob.status == status)
    jobs = db.execute(query.order_by(VineImageRecoveryJob.updated_at.desc()).limit(250)).scalars().all()
    linked_listing_ids = {job.listing_id for job in jobs if job.listing_id}
    linked_listings = {
        listing.id: listing
        for listing in db.execute(
            select(Listing).where(
                Listing.user_id == current_user.id,
                Listing.id.in_(linked_listing_ids),
                Listing.source_type == "amazon_vine",
            )
        ).scalars().all()
    } if linked_listing_ids else {}
    # Candidate rows are durable review evidence, but older queue entries may
    # point at media discovered for a neighboring ASIN. Enrich in one bounded
    # query so the UI can distinguish those candidates before offering attach.
    candidate_ids = set()
    for job in jobs:
        for candidate in job.candidates_json or []:
            if not isinstance(candidate, dict) or candidate.get("image_id") is None:
                continue
            try:
                candidate_id = int(candidate["image_id"])
            except (TypeError, ValueError):
                continue
            if candidate_id > 0:
                candidate_ids.add(candidate_id)
    candidate_media = {}
    if candidate_ids:
        candidate_media = {
            image.id: image
            for image in db.execute(
                select(Image).where(
                    Image.user_id == current_user.id,
                    Image.id.in_(candidate_ids),
                )
            ).scalars().all()
        }
    serialized = []
    for job in jobs:
        payload = serialize_job(job)
        listing = linked_listings.get(job.listing_id)
        if listing:
            marketplace_data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
            preflight_root = marketplace_data.get("marketplace_preflight") if isinstance(marketplace_data.get("marketplace_preflight"), dict) else {}
            by_marketplace = preflight_root.get("by_marketplace") if isinstance(preflight_root.get("by_marketplace"), dict) else {}
            ebay = by_marketplace.get("ebay") if isinstance(by_marketplace.get("ebay"), dict) else {}
            blockers = ebay.get("submission_blockers") or ebay.get("blockers") or []
            payload["listing"] = {
                "id": listing.id,
                "title": listing.title,
                "status": getattr(listing.status, "value", listing.status),
                "gallery_count": len(listing.listing_images or []),
                "ebay_readiness": ebay.get("status") or "not_checked",
                "ebay_blockers": [
                    {
                        "code": row.get("code") if isinstance(row, dict) else None,
                        "message": row.get("message") if isinstance(row, dict) else str(row),
                    }
                    for row in blockers[:8]
                ],
            }
        else:
            payload["listing"] = None
        candidates = []
        listing_media_paths = {
            str(row.get("storage_path") or "")
            for row in (listing.listing_images or [])
            if listing and isinstance(row, dict) and row.get("storage_path")
        } if listing else set()
        listing_media_by_path = {
            str(row.get("storage_path") or ""): row
            for row in (listing.listing_images or [])
            if listing and isinstance(row, dict) and row.get("storage_path")
        } if listing else {}
        for raw_candidate in payload["candidates"]:
            candidate = dict(raw_candidate) if isinstance(raw_candidate, dict) else {}
            image_id = candidate.get("image_id")
            try:
                candidate_id = int(image_id) if image_id is not None else None
            except (TypeError, ValueError):
                candidate_id = None
            image = candidate_media.get(candidate_id) if candidate_id else None
            media_identity = candidate_media_identity(job, candidate, image)
            media_identity["file_available"] = candidate_file_exists(candidate, image)
            media_identity["attachable_for_review"] = bool(
                media_identity["attachable_for_review"] and media_identity["file_available"]
            )
            candidate["media_identity"] = media_identity
            candidate_path = str(candidate.get("storage_path") or "")
            candidate["attached_in_listing"] = bool(candidate_path and candidate_path in listing_media_paths)
            candidate["attached_to_listing"] = bool(candidate.get("attached_to_listing") or candidate["attached_in_listing"])
            listing_media = listing_media_by_path.get(candidate_path)
            if listing_media:
                candidate["listing_media_state"] = listing_media.get("operator_state") or "suggested"
                candidate["listing_media_is_reference"] = bool(listing_media.get("is_reference"))
                if listing_media.get("operator_state") == "rejected" or listing_media.get("operator_rejected"):
                    candidate["operator_state"] = "rejected"
            candidates.append(candidate)
        payload["candidates"] = candidates
        serialized.append(payload)
    return serialized


@router.post("/image-recovery-jobs/{job_id}/retry")
def retry_vine_image_recovery_job(
    job_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    job = db.execute(select(VineImageRecoveryJob).where(VineImageRecoveryJob.id == job_id, VineImageRecoveryJob.user_id == current_user.id)).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Image recovery request not found")
    if job.status in {"collecting", "submitting", "review_required"}:
        raise HTTPException(status_code=409, detail=f"Recovery request is {job.status}")
    if job.attempts >= 4:
        raise HTTPException(status_code=409, detail="Automatic retry limit reached; request needs manual handling")
    job.status = "pending_authorization"
    job.next_attempt_at = datetime.utcnow()
    job.last_error = None
    db.add(job)
    db.commit()
    return serialize_job(job)


@router.post("/image-recovery-jobs/{job_id}/candidates/{candidate_index}/attach")
def attach_vine_image_recovery_candidate(
    job_id: int,
    candidate_index: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Explicitly add a recovered candidate to a listing as a pending reference."""
    ensure_vine_access(current_user)
    job = db.execute(select(VineImageRecoveryJob).where(VineImageRecoveryJob.id == job_id, VineImageRecoveryJob.user_id == current_user.id)).scalar_one_or_none()
    if not job or candidate_index < 0 or candidate_index >= len(job.candidates_json or []):
        raise HTTPException(status_code=404, detail="Recovery candidate not found")
    if not job.listing_id:
        raise HTTPException(status_code=409, detail="Recovery job is not linked to a listing")
    listing = db.execute(select(Listing).where(Listing.id == job.listing_id, Listing.user_id == current_user.id, Listing.source_type == "amazon_vine")).scalar_one_or_none()
    if not listing:
        raise HTTPException(status_code=404, detail="Vine listing not found")
    listing_metadata = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
    listing_asin = str(listing_metadata.get("asin") or listing_metadata.get("amazon_match_asin") or "").strip().upper()
    if listing_asin != job.asin.upper():
        raise HTTPException(status_code=409, detail="Recovery ASIN does not match the linked Vine listing")
    candidate = dict(job.candidates_json[candidate_index])
    if candidate.get("operator_state") == "rejected":
        raise HTTPException(status_code=409, detail="Candidate was rejected and cannot be attached")
    image = db.execute(select(Image).where(Image.id == candidate.get("image_id"), Image.user_id == current_user.id)).scalar_one_or_none()
    identity = candidate_media_identity(job, candidate, image)
    if not identity["attachable_for_review"]:
        raise HTTPException(
            status_code=409,
            detail="Candidate evidence does not safely match this recovery job; review its ASIN, source URL, and content hash.",
        )
    public_path = candidate.get("storage_path") or image.local_path
    existing_media = next(
        (row for row in (listing.listing_images or []) if isinstance(row, dict) and str(row.get("storage_path") or "") == str(public_path)),
        None,
    )
    if existing_media and (existing_media.get("operator_state") == "rejected" or existing_media.get("operator_rejected")):
        raise HTTPException(status_code=409, detail="Candidate was rejected on the linked listing and cannot be reattached")
    file_check = inspect_candidate_file(candidate, image)
    if not file_check["available"] or not file_check["valid_image"] or not file_check["hash_matches"]:
        raise HTTPException(
            status_code=409,
            detail=f"Candidate file is missing, corrupt, a known placeholder, or does not match its stored hash ({file_check['reason'] or file_check['quality_verdict']}).",
        )
    images = [dict(row) for row in (listing.listing_images or []) if isinstance(row, dict)]
    was_already_associated = any(row.get("storage_path") == public_path for row in images)
    if not was_already_associated:
        images.append({
            "storage_path": public_path, "source_url": image.source_url,
            "source_page_url": candidate.get("source_page_url") or (job.page_evidence_json.get("source_url") if isinstance(job.page_evidence_json, dict) else None),
            "source_platform": "amazon", "role": "gallery", "operator_state": "suggested",
            "is_reference": True, "is_primary": False, "display_order": len(images),
            "metadata": {
                "source": "amazon_vine_browser_gallery_candidate", "asin": job.asin,
                "identity_state": identity.get("identity_state"),
                "identity_method": identity.get("identity_method") or "unknown",
                "source_page_asin": identity.get("page_asin"),
                "source_page_title": candidate.get("source_title"),
                "candidate_acquired_at": candidate.get("acquired_at") or candidate.get("collected_at") or candidate.get("fetched_at") or candidate.get("downloaded_at") or candidate.get("acquisition_timestamp"),
                "variation_evidence": candidate.get("variation_evidence") or candidate.get("identity_evidence"),
                "candidate_sha256": file_check.get("sha256"),
                "file_quality_verdict": file_check.get("quality_verdict"),
                "rights_state": "unverified",
                "operator_review_required": True,
            },
        })
        urls = list(listing.image_urls or [])
        if public_path not in urls:
            urls.append(public_path)
        listing.image_urls = urls
        for marketplace in ("ebay", "facebook"):
            invalidate_marketplace_preflight(listing, marketplace)
    primary = next((row for row in images if row.get("role") == "primary" or row.get("is_primary") is True), None)
    if primary is None:
        primary = next((row for row in images if row.get("operator_state") == "approved" or row.get("operator_selected") is True), None)
    if primary is None:
        primary = next((row for row in images if row.get("operator_state") != "rejected"), None)
    if primary is not None:
        for row in images:
            row["is_primary"] = row is primary
            if row is primary:
                row["role"] = "primary"
            elif row.get("role") == "primary":
                row["role"] = "gallery"
    listing.listing_images = images
    listing.image_urls = list(dict.fromkeys(
        [str(row.get("storage_path") or row.get("url") or "").strip() for row in images
         if row.get("operator_state") != "rejected" and (row.get("storage_path") or row.get("url"))]
    ))
    candidate["attached_to_listing"] = True
    candidate["attached_at"] = datetime.utcnow().isoformat()
    candidates = list(job.candidates_json or [])
    candidates[candidate_index] = candidate
    job.candidates_json = candidates
    db.add(listing)
    db.add(job)
    db.commit()
    preflight_jobs = {}
    if not was_already_associated:
        for marketplace in ("ebay", "facebook"):
            preflight_jobs[marketplace] = queue_listing_marketplace_preflight(
                listing.id, marketplace, reason="vine_reference_image_attached_for_review",
            )
    return {
        "listing_id": listing.id, "candidate": candidate,
        "image_review_state": "suggested", "rights_state": "unverified",
        "already_associated": was_already_associated,
        "preflight_jobs": preflight_jobs,
    }


@router.post("/image-recovery-jobs/{job_id}/candidates/{candidate_index}/reject")
def reject_vine_image_recovery_candidate(
    job_id: int,
    candidate_index: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    job = db.execute(select(VineImageRecoveryJob).where(VineImageRecoveryJob.id == job_id, VineImageRecoveryJob.user_id == current_user.id)).scalar_one_or_none()
    if not job or candidate_index < 0 or candidate_index >= len(job.candidates_json or []):
        raise HTTPException(status_code=404, detail="Recovery candidate not found")
    candidates = list(job.candidates_json or [])
    candidate = dict(candidates[candidate_index])
    candidate["operator_state"] = "rejected"
    candidate["rejected_at"] = datetime.utcnow().isoformat()
    listing = None
    if job.listing_id:
        listing = db.execute(select(Listing).where(Listing.id == job.listing_id, Listing.user_id == current_user.id, Listing.source_type == "amazon_vine")).scalar_one_or_none()
        if not listing:
            raise HTTPException(status_code=404, detail="Vine listing not found")
        listing_metadata = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
        listing_asin = str(listing_metadata.get("asin") or listing_metadata.get("amazon_match_asin") or "").strip().upper()
        if listing_asin != job.asin.upper():
            raise HTTPException(status_code=409, detail="Recovery ASIN does not match the linked Vine listing")
        candidate_path = str(candidate.get("storage_path") or "")
        images = [dict(row) for row in (listing.listing_images or []) if isinstance(row, dict)]
        changed = False
        for image_row in images:
            if str(image_row.get("storage_path") or "") != candidate_path:
                continue
            image_row.update({"operator_state": "rejected", "operator_approved": False, "operator_rejected": True})
            changed = True
        if changed:
            listing.listing_images = images
            for marketplace in ("ebay", "facebook"):
                invalidate_marketplace_preflight(listing, marketplace)
            db.add(listing)
    candidates[candidate_index] = candidate
    job.candidates_json = candidates
    db.add(job)
    db.commit()
    preflight_jobs = {}
    if listing and changed:
        for marketplace in ("ebay", "facebook"):
            preflight_jobs[marketplace] = queue_listing_marketplace_preflight(
                listing.id, marketplace, reason="vine_reference_image_rejected",
            )
    return {"job_id": job.id, "listing_id": listing.id if listing else None, "candidate_index": candidate_index, "operator_state": "rejected", "preflight_jobs": preflight_jobs}


@router.post("/upload", response_model=VineImportBatchResponse)
async def upload_vine_report(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    payload = await file.read()
    user_id = getattr(current_user, "id", None)
    try:
        create_process_notification(
            db,
            user_id=user_id,
            notification_type="vine_import",
            title="Vine upload received",
            message=f"Parsing {file.filename or 'Vine report'} and preparing draft build.",
            href="/imports/vine",
            metadata_json={"stage": "upload_received", "filename": file.filename or "vine-report"},
        )
        db.commit()
        batch = service.create_batch_from_upload(
            db,
            current_user=current_user,
            filename=file.filename or "vine-report",
            file_bytes=payload,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        db.rollback()
        logger.exception("Vine report upload parse failed", extra={"upload_filename": file.filename, "user_id": user_id})
        raise HTTPException(status_code=400, detail=f"Vine report upload failed: {exc}") from exc
    try:
        create_process_notification(
            db,
            user_id=current_user.id,
            notification_type="vine_import",
            title="Vine draft build started",
            message=f"Batch #{batch.id} is being converted into listings.",
            href="/imports/vine?batch=" + str(batch.id),
            metadata_json={"stage": "draft_build_started", "batch_id": batch.id},
        )
        db.commit()
        # Production uploads are acknowledged after parsing and handed to the
        # durable worker.  Amazon enrichment can involve many bounded network
        # calls; keeping it in the request used to leave parsed batches with
        # no drafts when the client/server timed out.  Development/test mode
        # retains the synchronous path for deterministic local API tests.
        if str(settings.environment or "").lower() in {"production", "staging"}:
            queued_stats = dict(batch.stats_json or {})
            queued_stats["auto_build_status"] = "queued"
            queued_stats["auto_build_queued_at"] = datetime.now(UTC).isoformat()
            batch.stats_json = queued_stats
            db.add(batch)
            db.commit()
            build_vine_batch_drafts_task.delay(batch.id, current_user.id)
        else:
            service.auto_build_batch_drafts(
                db,
                batch=batch,
                item_ids=None,
                new_only=True,
                include_cancelled=True,
            )
        try:
            repair_recent_vine_images_task.delay(current_user.id)
        except Exception as task_exc:  # noqa: BLE001
            logger.warning(
                "Vine image retry queue unavailable; continuing without background enqueue",
                extra={"batch_id": batch.id, "user_id": user_id, "error": str(task_exc)},
            )
            batch = db.get(VineImportBatch, batch.id)
            if batch is not None:
                current_stats = dict(batch.stats_json or {})
                current_stats["recent_image_retry_enqueue_error"] = str(task_exc)
                batch.stats_json = current_stats
                db.add(batch)
                db.commit()
        db.refresh(batch)
        create_process_notification(
            db,
            user_id=current_user.id,
            notification_type="vine_import",
            title=("Vine draft build queued" if str(settings.environment or "").lower() in {"production", "staging"} else "Vine draft build complete"),
            message=(
                f"Batch #{batch.id} was parsed and queued for draft creation. Open Import History to track progress."
                if str(settings.environment or "").lower() in {"production", "staging"}
                else f"Batch #{batch.id} finished with {batch.drafts_created_count or 0} draft(s)."
            ),
            href="/imports/vine?batch=" + str(batch.id),
            metadata_json={
                "stage": ("draft_build_queued" if str(settings.environment or "").lower() in {"production", "staging"} else "draft_build_completed"),
                "batch_id": batch.id,
                "drafts_created_count": batch.drafts_created_count or 0,
                "parsed_count": batch.parsed_count,
            },
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("Vine report auto-build failed", extra={"batch_id": batch.id, "user_id": user_id})
        batch = db.get(VineImportBatch, batch.id)
        if batch is not None:
            current_stats = dict(batch.stats_json or {})
            current_stats["auto_build_error"] = str(exc)
            batch.stats_json = current_stats
            db.add(batch)
            db.commit()
        create_process_notification(
            db,
            user_id=user_id,
            notification_type="vine_import",
            title="Vine draft build failed",
            message=str(exc),
            href="/imports/vine?batch=" + str(batch.id),
            metadata_json={"stage": "draft_build_failed", "batch_id": batch.id, "error": str(exc)},
        )
        db.commit()
    items = db.execute(select(VineImportItem).where(VineImportItem.batch_id == batch.id).order_by(VineImportItem.id.asc())).scalars().all()
    return VineImportBatchResponse.model_validate({**batch.__dict__, "items": items})


@router.get("/batches")
def list_vine_batches(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batches = db.execute(
        select(VineImportBatch).where(VineImportBatch.user_id == current_user.id).order_by(VineImportBatch.created_at.desc())
    ).scalars().all()
    return [VineImportBatchResponse.model_validate(batch) for batch in batches]


@router.get("/batches/{batch_id}", response_model=VineImportBatchResponse)
def get_vine_batch(
    batch_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    # Repair legacy rows whose durable Listing exists but whose import row only
    # retained the older inventory_item_id (or lost the link entirely).
    service.reconcile_import_item_listing_links(db, batch=batch)
    items = db.execute(select(VineImportItem).where(VineImportItem.batch_id == batch.id).order_by(VineImportItem.id.asc())).scalars().all()
    return VineImportBatchResponse.model_validate({**batch.__dict__, "items": items})


@router.get("/batches/{batch_id}/image-reconciliation-preview")
def preview_vine_image_reconciliation(
    batch_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Read-only, tenant-scoped scope report; never fetches media or changes listings."""
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    return service.preview_vine_image_reconciliation(db, user_id=current_user.id, batch_id=batch.id)


@router.post("/batches/{batch_id}/fetch-media")
def fetch_vine_media(
    batch_id: int,
    payload: VineImportActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    return service.fetch_media(db, batch=batch, item_ids=payload.item_ids)


@router.post("/batches/{batch_id}/repair-images")
def repair_vine_images(
    batch_id: int,
    payload: VineImportActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    listing_ids: list[int] | None = None
    if payload.item_ids:
        items = db.execute(
            select(VineImportItem).where(
                VineImportItem.batch_id == batch.id,
                VineImportItem.id.in_(payload.item_ids),
            )
        ).scalars().all()
        listing_ids = sorted({int(item.listing_id) for item in items if item.listing_id})
        if not listing_ids:
            return {
                "updated": 0,
                "removed_unsafe": 0,
                "already_present": 0,
                "missing_asin": 0,
                "no_cache": 0,
                "bridge_refetched": 0,
                "bridge_failed": 0,
                "total_vine_listings": 0,
                "processed": 0,
                "listing_ids": [],
                "batch_id": batch.id,
            }
    return service.repair_vine_listing_images(
        db,
        user_id=current_user.id,
        batch_id=batch.id,
        listing_ids=listing_ids,
        include_archived=False,
        force_refresh=True,
        force_media_retry=True,
        use_bridge_session=True,
        only_missing_images=False,
        limit=None,
    )


@router.post("/batches/{batch_id}/create-inventory")
def create_vine_inventory(
    batch_id: int,
    payload: VineImportActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    return service.create_inventory_records(
        db,
        batch=batch,
        item_ids=payload.item_ids,
        include_locked=payload.include_locked,
        include_cancelled=payload.include_cancelled,
    )


@router.post("/batches/{batch_id}/create-drafts")
def create_vine_drafts(
    batch_id: int,
    payload: VineImportActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    return service.create_listing_drafts(
        db,
        batch=batch,
        item_ids=payload.item_ids,
        include_cancelled=payload.include_cancelled,
        fetch_media_first=payload.fetch_media_first,
        require_media_for_asin=payload.require_media_for_asin,
        allow_drafts_without_media=payload.allow_drafts_without_media,
    )


@router.post("/batches/{batch_id}/auto-build")
def auto_build_vine_drafts(
    batch_id: int,
    payload: VineImportActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    # Claim this batch row while deciding whether to enqueue. Upload already
    # schedules its automatic build; the UI may call this route immediately
    # after receiving the upload response. Without a locked state check that
    # creates two workers for the same batch and can create duplicate listings.
    batch = db.execute(
        select(VineImportBatch)
        .where(VineImportBatch.id == batch_id)
        .with_for_update()
    ).scalar_one_or_none()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    if str(settings.environment or "").lower() in {"production", "staging"}:
        queued_stats = dict(batch.stats_json or {})
        current_status = str(queued_stats.get("auto_build_status") or "").lower()
        queued_at = None
        try:
            queued_at = datetime.fromisoformat(str(queued_stats.get("auto_build_queued_at") or ""))
            if queued_at.tzinfo is None:
                queued_at = queued_at.replace(tzinfo=UTC)
        except ValueError:
            queued_at = getattr(batch, "updated_at", None) or batch.created_at
            if queued_at is not None and queued_at.tzinfo is None:
                queued_at = queued_at.replace(tzinfo=UTC)
        stale_queued = current_status == "queued" and queued_at is not None and datetime.now(UTC) - queued_at > timedelta(minutes=10)
        if current_status == "processing" or (current_status == "queued" and not stale_queued):
            return {"batch_id": batch.id, "status": current_status, "already_queued": True, "new_only": payload.new_only}
        queued_stats["auto_build_status"] = "queued"
        queued_stats["auto_build_queued_at"] = datetime.now(UTC).isoformat()
        queued_stats.pop("auto_build_error", None)
        batch.stats_json = queued_stats
        db.add(batch)
        db.commit()
        build_vine_batch_drafts_task.delay(batch.id, current_user.id)
        result = {"batch_id": batch.id, "status": "queued", "new_only": payload.new_only}
    else:
        result = service.auto_build_batch_drafts(
            db,
            batch=batch,
            item_ids=payload.item_ids,
            new_only=payload.new_only,
            include_cancelled=payload.include_cancelled,
        )
    repair_recent_vine_images_task.delay(current_user.id)
    return result


@router.post("/batches/{batch_id}/refresh-drafts")
def refresh_vine_draft_metadata(
    batch_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    batch = db.get(VineImportBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    ensure_user_owns_resource(current_user, batch.user_id)
    result = service.refresh_batch_drafts_from_stored_amazon_facts(db, batch=batch)
    repair_recent_vine_images_task.delay(current_user.id)
    return result


@router.patch("/items/{item_id}", response_model=VineImportItemResponse)
def update_vine_item(
    item_id: int,
    payload: VineImportItemUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    item = db.get(VineImportItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    ensure_user_owns_resource(current_user, item.user_id)
    for key, value in payload.model_dump(exclude_none=True).items():
        setattr(item, key, value)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.post("/items/{item_id}/retry-discovery", response_model=VineImportItemResponse)
def retry_vine_item_discovery(
    item_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_vine_access(current_user)
    item = db.get(VineImportItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    ensure_user_owns_resource(current_user, item.user_id)
    service.retry_item_discovery(db, item=item)
    db.refresh(item)
    return item
