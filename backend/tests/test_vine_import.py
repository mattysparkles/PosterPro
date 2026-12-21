from __future__ import annotations

import zipfile
import asyncio
from datetime import date, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi import UploadFile

from app.core.config import settings
from app.models.enums import ListingStatus
from app.api.schemas import VineImportActionRequest
from app.api.vine_imports import (
    auto_build_vine_drafts,
    create_vine_drafts,
    create_vine_inventory,
    list_vine_batches,
    list_vine_image_recovery_jobs,
    preview_vine_image_reconciliation,
    repair_vine_images,
    upload_vine_report,
)
from app.models.models import Image, IntakeNotification, Listing, MarketplaceAccount, ProductMediaCache, User, VineImageRecoveryJob, VineImportBatch, VineImportItem
from app.services.amazon_media import AmazonProductMediaProvider, _extract_amazon_product_facts
from app.services.image_quality import PRIME_LOGO_SHA256, filter_known_placeholders, merge_gallery_candidates, title_identity_tokens_match, validate_image_bytes
from app.services.amazon_product_discovery import AmazonProductDiscoveryService
from app.services.listing_review import normalize_listing_images
from app.services.listing_review import derive_shipping_profile
from app.services.marketplace_field_mapper import build_marketplace_payload
from app.services.marketplace_preflight import compute_payload_hash
from app.services.vine_import_service import VineImportService, _apply_fact_specifics, _clean_amazon_facts, _is_unsafe_vine_image, _merge_amazon_fact_evidence, _merge_dimension_specifics, _remove_vine_specific_noise, _vine_enrichment_stages, description_source_similarity
from app.services.vine_parser import calculate_vine_eligibility, parse_vine_csv, parse_vine_pdf, parse_vine_xlsx
from app.services.vine_policy import review_vine_product
from app.services.category_rules import is_source_noise_category, resolve_taxonomy_leaf, suggest_category_from_text, verified_category_id


def test_image_quality_flags_known_prime_asset_before_identity_is_assumed():
    result = validate_image_bytes(b"placeholder bytes", source_url="https://m.media-amazon.com/images/G/01/marketing/prime/2022PrimeBrand/Logos/Prime_Logo_RGB_Prime_Blue_MASTER.png", expected_asin="B000000001")
    assert result["verdict"] == "confirmed_placeholder"
    assert "known_amazon_prime_logo_asset" in result["reasons"]


def test_image_quality_requires_exact_page_and_variant_evidence():
    from io import BytesIO
    from PIL import Image as PILImage
    out = BytesIO()
    PILImage.new("RGB", (400, 400), "white").save(out, format="JPEG")
    data = out.getvalue()
    assert validate_image_bytes(data, expected_asin="B000000001")["verdict"] == "identity_unverified"
    assert validate_image_bytes(data, expected_asin="B000000001", page_asin="B000000002")["verdict"] == "wrong_product"
    assert validate_image_bytes(data, expected_asin="B000000001", page_asin="B000000001", expected_variant="2-pack", selected_variant="1-pack")["verdict"] == "wrong_product"
    assert validate_image_bytes(data, expected_asin="B000000001", page_asin="B000000001", expected_variant="2-pack", selected_variant="2-pack")["verdict"] == "valid_exact_product"


def test_title_identity_match_requires_variant_tokens():
    assert title_identity_tokens_match(
        "Siftary 100 Pack 16.9 oz Clear PET Cups",
        "Siftary 100 Pack 16.9 oz Clear PET Cups with Lids",
    )
    assert not title_identity_tokens_match(
        "Siftary 100 Pack 16.9 oz Clear PET Cups",
        "Siftary 100 Pack 12 oz Clear PET Cups with Lids",
    )


def test_title_identity_uses_structured_variant_evidence_not_every_marketing_word():
    from app.services.image_quality import product_title_identity

    result = product_title_identity(
        "FOGATTI InstaShower 8 Pro RV Tankless Water Heater, Propane, 12V DC, White",
        "Fogatti 8 Pro InstaShower RV Propane Tankless Heater White 12 V",
    )
    assert result["matched"] is True
    assert result["confidence"] == "high"
    assert not product_title_identity(
        "FOGATTI InstaShower 8 Pro RV Tankless Water Heater 12V White",
        "FOGATTI InstaShower 8 Pro RV Tankless Water Heater 12V Black",
    )["matched"]
    assert not product_title_identity(
        "Siftary 100 Pack 16.9 oz Clear PET Cups",
        "Siftary 100 Pack 12 oz Clear PET Cups with Lids",
    )["matched"]
    assert product_title_identity(
        "Portable Desk Lamp with Dimmable LED",
        "BrightGlow LED Desk Light with Adjustable Dimming",
    )["matched"] is True


def test_structured_catalog_identifiers_override_title_wording():
    from app.services.image_quality import product_title_identity

    assert product_title_identity(
        "Brand marketing title with different wording", "Manufacturer product page title",
        {"brand": "Fogatti", "model": "RF030A0N"},
        {"brand": "Fogatti", "model_number": "RF030A0N"},
    )["matched"] is True
    conflict = product_title_identity(
        "Brand model RF030A0N", "Brand model RF030A1N",
        {"model": "RF030A0N"}, {"model": "RF030A1N"},
    )
    assert conflict["matched"] is False
    assert "model_conflict" in conflict["reasons"]
    same_model_wrong_variant = product_title_identity(
        "Brand model RF030A0N White", "Brand model RF030A0N Black",
        {"model": "RF030A0N"}, {"model": "RF030A0N"},
    )
    assert same_model_wrong_variant["matched"] is False
    assert "color_conflict" in same_model_wrong_variant["reasons"]


def test_known_prime_asset_hash_fixture_is_stable():
    assert len(PRIME_LOGO_SHA256) == 64


def test_amazon_product_image_extractor_excludes_prime_brand_graphic():
    from app.services.amazon_media import _extract_amazon_product_images
    prime = "https://m.media-amazon.com/images/G/01/marketing/prime/2022PrimeBrand/Logos/Prime_Logo_RGB_Prime_Blue_MASTER.png"
    product = "https://m.media-amazon.com/images/I/real-product-front.jpg"
    html = f'''<meta property="og:image" content="{prime}">
      <div id="imgTagWrapperId"><img id="landingImage" data-old-hires="{product}" /></div>'''
    assert _extract_amazon_product_images(html) == [product]


PRIME_TEST_URL = "https://m.media-amazon.com/images/G/01/marketing/prime/2022PrimeBrand/Logos/Prime_Logo_RGB_Prime_Blue_MASTER.png"
GOOD_TEST_URLS = [f"https://m.media-amazon.com/images/I/product-{index}.jpg" for index in range(5)]


def test_gallery_filter_prime_logo_as_only_image():
    kept, rejected = filter_known_placeholders([PRIME_TEST_URL])
    assert kept == []
    assert rejected[0]["verdict"] == "confirmed_placeholder"


def test_gallery_filter_prime_logo_plus_five_valid_candidates():
    kept, rejected = filter_known_placeholders([PRIME_TEST_URL, *GOOD_TEST_URLS])
    assert kept == GOOD_TEST_URLS
    assert len(rejected) == 1


def test_gallery_filter_valid_candidate_first_keeps_order_and_filters_prime():
    kept, _ = filter_known_placeholders([GOOD_TEST_URLS[0], PRIME_TEST_URL, *GOOD_TEST_URLS[1:]])
    assert kept == GOOD_TEST_URLS
    assert kept[0] == GOOD_TEST_URLS[0]


def test_gallery_filter_prime_primary_reselects_first_valid_alternate():
    kept, rejected = filter_known_placeholders([PRIME_TEST_URL, GOOD_TEST_URLS[0]])
    recalculated_primary = kept[0] if kept else None
    assert recalculated_primary == GOOD_TEST_URLS[0]
    assert len(rejected) == 1


def test_gallery_filter_all_invalid_assets_leaves_no_usable_candidate():
    kept, rejected = filter_known_placeholders([PRIME_TEST_URL, ""])
    assert kept == []
    assert len(rejected) == 2
    assert validate_image_bytes(b"corrupt image")["verdict"] == "decode_failed"


def test_gallery_retry_merge_preserves_good_candidates_and_deduplicates():
    merged, rejected = merge_gallery_candidates([GOOD_TEST_URLS[0], PRIME_TEST_URL, GOOD_TEST_URLS[1]], [GOOD_TEST_URLS[1], GOOD_TEST_URLS[2]])
    assert merged == GOOD_TEST_URLS[:3]
    assert len(rejected) == 1


def test_cached_gallery_filters_prime_per_image_and_recalculates_primary_without_deleting_source_records(db_session, monkeypatch, tmp_path):
    from PIL import Image as PILImage
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    PILImage.new("RGB", (400, 400), "white").save(tmp_path / "good.jpg", format="JPEG")
    user = User(email=f"vine-gallery-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    prime = Image(user_id=user.id, source_url=PRIME_TEST_URL, local_path=str(tmp_path / "prime.png"))
    good = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(tmp_path / "good.jpg"))
    db_session.add_all([prime, good])
    db_session.flush()
    cache = ProductMediaCache(asin="B000000001", marketplace_region="US", primary_image_url="/media/prime.png", gallery_image_urls_json=["/media/prime.png", "/media/good.jpg"], local_asset_ids_json=[prime.id, good.id], fetch_status="fetched")
    db_session.add(cache)
    db_session.flush()
    result = AmazonProductMediaProvider(db_session)._filter_cached_gallery(cache)
    assert result["gallery_image_urls"] == ["/media/good.jpg"]
    assert result["primary_image_url"] == "/media/good.jpg"
    assert result["image_quality"]["verdict"] == "identity_unverified"
    assert db_session.get(Image, prime.id) is not None
    assert db_session.get(Image, good.id) is not None


def test_cached_gallery_rejects_known_prime_hash_when_local_url_hides_amazon_asset(db_session, monkeypatch, tmp_path):
    from app.services import amazon_media

    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    prime_path = tmp_path / "amazon-vine" / "catalog-front.png"
    good_path = tmp_path / "amazon-vine" / "catalog-alternate.jpg"
    prime_path.parent.mkdir(parents=True)
    prime_path.write_bytes(b"stored prime placeholder fixture")
    good_path.write_bytes(b"valid product image fixture")
    user = User(email=f"vine-hash-gallery-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    prime = Image(user_id=user.id, source_url="https://m.media-amazon.com/images/I/not-obviously-prime.png", local_path=str(prime_path))
    good = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(good_path))
    db_session.add_all([prime, good])
    db_session.flush()

    def validate(path, **kwargs):
        digest = PRIME_LOGO_SHA256 if str(path) == str(prime_path) else "b" * 64
        return {"verdict": "identity_unverified", "evidence": {"sha256": digest, "dimensions": [400, 400]}}

    monkeypatch.setattr(amazon_media, "validate_image_file", validate)
    cache = ProductMediaCache(
        asin="B000000001", marketplace_region="US",
        primary_image_url="/media/amazon-vine/catalog-front.png",
        gallery_image_urls_json=["/media/amazon-vine/catalog-front.png", "/media/amazon-vine/catalog-alternate.jpg"],
        local_asset_ids_json=[prime.id, good.id], fetch_status="fetched",
    )
    db_session.add(cache)
    db_session.flush()

    result = AmazonProductMediaProvider(db_session)._filter_cached_gallery(cache)

    assert result["gallery_image_urls"] == ["/media/amazon-vine/catalog-alternate.jpg"]
    assert result["primary_image_url"] == "/media/amazon-vine/catalog-alternate.jpg"
    assert result["rejected_images"][0]["verdict"] == "confirmed_placeholder"
    assert db_session.get(Image, prime.id) is not None


def test_vine_image_recovery_enqueue_is_per_user_asin_idempotent(db_session):
    from app.services.vine_image_recovery import enqueue_recovery
    user = User(email=f"vine-recovery-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    first = enqueue_recovery(db_session, user_id=user.id, asin="b000000001", title_hint="Sealed item")
    db_session.commit()
    second = enqueue_recovery(db_session, user_id=user.id, asin="B000000001", title_hint="Updated title")
    db_session.commit()
    assert first.id == second.id
    assert second.title_hint == "Sealed item"
    assert db_session.query(VineImageRecoveryJob).filter_by(user_id=user.id, asin="B000000001").count() == 1


def test_vine_image_recovery_jobs_are_idempotent_per_listing_and_support_title_only(db_session):
    from app.services.vine_image_recovery import enqueue_recovery

    user = User(email=f"vine-title-only-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    first_listing = Listing(user_id=user.id, source_type="amazon_vine", title="Brand Model X blue 2-pack")
    second_listing = Listing(user_id=user.id, source_type="amazon_vine", title="Brand Model X blue 2-pack")
    title_listing = Listing(user_id=user.id, source_type="amazon_vine", title="Exact product name 4-pack")
    db_session.add_all([first_listing, second_listing, title_listing])
    db_session.flush()

    first = enqueue_recovery(db_session, user_id=user.id, asin="B000000099", title_hint=first_listing.title, listing_id=first_listing.id)
    same = enqueue_recovery(db_session, user_id=user.id, asin="B000000099", title_hint="Updated title", listing_id=first_listing.id)
    second = enqueue_recovery(db_session, user_id=user.id, asin="B000000099", title_hint=second_listing.title, listing_id=second_listing.id)
    title_only = enqueue_recovery(db_session, user_id=user.id, asin=None, title_hint=title_listing.title, listing_id=title_listing.id)
    title_only_again = enqueue_recovery(db_session, user_id=user.id, asin=None, title_hint=title_listing.title, listing_id=title_listing.id)
    db_session.commit()

    assert first.id == same.id
    assert first.id != second.id
    assert first.listing_id == first_listing.id
    assert second.listing_id == second_listing.id
    assert title_only.id == title_only_again.id
    assert title_only.asin is None
    assert title_only.title_hint == "Exact product name 4-pack"


def test_vine_scheduled_reconciliation_does_not_reopen_manual_review_job(db_session):
    from app.services.vine_image_recovery import enqueue_recovery

    user = User(email=f"vine-retry-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Retryable product")
    db_session.add(listing)
    db_session.flush()
    job = VineImageRecoveryJob(
        user_id=user.id, listing_id=listing.id, asin="B000000098",
        title_hint=listing.title, status="manual_review_required", attempts=1,
    )
    db_session.add(job)
    db_session.commit()

    resumed = enqueue_recovery(db_session, user_id=user.id, asin=job.asin, title_hint=listing.title, listing_id=listing.id)

    assert resumed.id == job.id
    assert resumed.status == "manual_review_required"


def test_vine_operator_retry_reopens_exhausted_review_job_and_keeps_audit_history(db_session):
    from app.services.vine_image_recovery import enqueue_recovery

    user = User(email=f"vine-explicit-retry-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Retry after review")
    db_session.add(listing)
    db_session.flush()
    job = VineImageRecoveryJob(
        user_id=user.id, listing_id=listing.id, asin="B000000097",
        title_hint=listing.title, status="manual_review_required", attempts=4,
        last_error="Source session expired", page_evidence_json={"candidate_count": 2},
    )
    db_session.add(job)
    db_session.commit()

    resumed = enqueue_recovery(
        db_session, user_id=user.id, asin=job.asin, title_hint=listing.title,
        listing_id=listing.id, explicit_retry=True,
    )

    assert resumed.id == job.id
    assert resumed.status == "pending"
    assert resumed.attempts == 0
    assert resumed.next_attempt_at is not None
    assert resumed.page_evidence_json["candidate_count"] == 2
    history = resumed.page_evidence_json["operator_retry_history"][-1]
    assert history["prior_status"] == "manual_review_required"
    assert history["prior_attempts"] == 4
    assert history["prior_error"] == "Source session expired"
    assert history["reason"] == "operator_selected_image_recovery_retry"
    assert history["requested_at"]


def test_vine_recovery_staging_batch_enqueues_twenty_prime_placeholders_without_publication(db_session):
    user = User(email=f"vine-recovery-batch-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="staging.csv", source_type="csv")
    db_session.add(batch)
    db_session.flush()
    listings = []
    for index in range(20):
        asin = f"B0TEST{index:04d}"  # ten-character, isolated fixture identity
        listing = Listing(
            user_id=user.id, source_type="amazon_vine", title=f"Staging product {index}",
            source_metadata={"asin": asin},
            image_urls=[PRIME_TEST_URL],
            listing_images=[{"storage_path": PRIME_TEST_URL, "role": "primary", "is_primary": True}],
        )
        db_session.add(listing)
        db_session.flush()
        db_session.add(VineImportItem(
            batch_id=batch.id, user_id=user.id, asin=asin,
            product_name=listing.title, order_date=date(2026, 10, 1),
            eligibility_status="eligible", listing_id=listing.id,
            inventory_item_id=listing.id,
        ))
        listings.append(listing)
    db_session.flush()

    result = VineImportService().enqueue_missing_vine_image_recovery_jobs(
        db_session, user_id=user.id, since_order_date=date(2026, 6, 15),
        include_archived=False, limit=20,
    )

    assert result == {"eligible": 20, "created": 20, "reopened": 0, "already_queued": 0,
                      "recovered_from_cache": 0,
                      "has_usable_media": 0, "missing_asin": 0,
                      "title_only_jobs_created": 0, "archived": 0}
    jobs = db_session.query(VineImageRecoveryJob).filter_by(user_id=user.id).all()
    assert len(jobs) == 20
    assert all(job.status == "pending" and job.attempts == 0 for job in jobs)
    assert all(listing.ebay_listing_id is None and listing.status == ListingStatus.draft for listing in listings)


def _write_recovery_test_image(tmp_path, monkeypatch, name):
    from hashlib import sha256
    from io import BytesIO
    from PIL import Image as PILImage
    from app.services.vine_image_recovery import settings as recovery_settings

    monkeypatch.setattr(recovery_settings, "storage_root", str(tmp_path))
    path = tmp_path / name
    PILImage.new("RGB", (500, 500), (31, 67, 103)).save(path, format="JPEG")
    return path, sha256(path.read_bytes()).hexdigest()


def test_image_recovery_candidate_requires_operator_attach_and_remains_pending_reference(db_session, tmp_path, monkeypatch):
    from app.api.vine_imports import attach_vine_image_recovery_candidate
    path, digest = _write_recovery_test_image(tmp_path, monkeypatch, "candidate.jpg")
    queued = []
    monkeypatch.setattr("app.api.vine_imports.queue_listing_marketplace_preflight", lambda listing_id, marketplace, **kwargs: queued.append((listing_id, marketplace)) or {"queued": True, "status": "queued"})
    user = User(email=f"vine-review-candidate-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="New sealed item",
                      source_metadata={"asin": "B000000001"}, image_urls=[], listing_images=[])
    db_session.add(listing)
    db_session.flush()
    asset = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(path), image_metadata={"asin": "B000000001", "sha256": digest, "rights_state": "unverified"})
    db_session.add(asset)
    db_session.flush()
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B000000001", status="review_required", candidates_json=[{"image_id": asset.id, "storage_path": "/media/candidate.jpg", "operator_state": "pending_review", "rights_status": "unverified"}], page_evidence_json={"source_url": "https://www.amazon.com/dp/B000000001"})
    db_session.add(job)
    db_session.commit()
    result = attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    db_session.refresh(listing)
    candidate = listing.listing_images[0]
    assert result["image_review_state"] == "suggested"
    assert candidate["is_reference"] is True
    assert candidate["operator_state"] == "suggested"
    assert candidate["metadata"]["rights_state"] == "unverified"
    assert candidate["metadata"]["identity_state"] == "asin_verified_variant_unverified"
    assert listing.image_urls == ["/media/candidate.jpg"]
    assert candidate["metadata"]["candidate_sha256"] == digest
    assert candidate["is_primary"] is True
    assert result["preflight_jobs"]["ebay"]["queued"] is True
    assert queued == [(listing.id, "ebay"), (listing.id, "facebook")]


def test_recovery_candidate_uses_request_identity_when_shared_image_row_has_older_asin(db_session, tmp_path, monkeypatch):
    from app.api.vine_imports import attach_vine_image_recovery_candidate
    path, digest = _write_recovery_test_image(tmp_path, monkeypatch, "shared-hub.jpg")
    monkeypatch.setattr("app.api.vine_imports.queue_listing_marketplace_preflight", lambda *_args, **_kwargs: {"queued": True})

    user = User(email=f"vine-shared-media-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", title="USB C Hub 14 in 1",
        source_metadata={"asin": "B0HGLHH7PL"}, image_urls=[], listing_images=[],
    )
    db_session.add(listing)
    db_session.flush()
    source_url = "https://m.media-amazon.com/images/I/test-hub.jpg"
    evidence = {
        "requested_asin": "B0HGLHH7PL", "page_asin": "B0HGLHH7PL",
        "identity_method": "asin_cross_check", "identity_state": "asin_verified",
        "quality_evidence": {"sha256": digest},
    }
    # Media is content-addressed and reused across listings; its first record
    # may retain another ASIN even when this candidate has exact page evidence.
    asset = Image(user_id=user.id, source_url=source_url, local_path=str(path),
                  image_metadata={"asin": "B0HGLJ69MC", "sha256": digest})
    db_session.add(asset)
    db_session.flush()
    candidate = {
        "image_id": asset.id, "storage_path": "/media/shared-hub.jpg",
        "source_url": source_url, "source_page_url": "https://www.amazon.com/dp/B0HGLHH7PL",
        "sha256": digest, "identity_state": "asin_verified_variant_unverified",
        "identity_evidence": evidence,
    }
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B0HGLHH7PL",
                               status="review_required", candidates_json=[candidate])
    db_session.add(job)
    db_session.commit()

    response = list_vine_image_recovery_jobs(db=db_session, current_user=user)
    returned = next(row for row in response if row["id"] == job.id)["candidates"][0]
    assert returned["media_identity"]["stored_media_asin"] == "B0HGLJ69MC"
    assert returned["media_identity"]["page_asin"] == "B0HGLHH7PL"
    assert returned["media_identity"]["attachable_for_review"] is True

    result = attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    db_session.refresh(listing)
    attached = listing.listing_images[0]
    assert result["image_review_state"] == "suggested"
    assert attached["metadata"]["asin"] == "B0HGLHH7PL"
    assert attached["metadata"]["source_page_asin"] == "B0HGLHH7PL"
    assert attached["metadata"]["rights_state"] == "unverified"


def test_recovery_candidate_rejects_conflicting_request_or_changed_media_hash(db_session, tmp_path, monkeypatch):
    from app.api.vine_imports import attach_vine_image_recovery_candidate
    path, digest = _write_recovery_test_image(tmp_path, monkeypatch, "mismatched.jpg")

    user = User(email=f"vine-mismatch-media-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Exact item",
                      source_metadata={"asin": "B000000001"}, image_urls=[], listing_images=[])
    db_session.add(listing)
    db_session.flush()
    asset = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(path),
                  image_metadata={"asin": "B000000001", "sha256": digest})
    db_session.add(asset)
    db_session.flush()
    candidate = {
        "image_id": asset.id, "source_url": GOOD_TEST_URLS[0], "sha256": "a" * 64,
        "identity_state": "asin_verified", "identity_evidence": {
            "requested_asin": "B000000001", "page_asin": "B000000001",
            "quality_evidence": {"sha256": "a" * 64},
        },
    }
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B000000001",
                               status="review_required", candidates_json=[candidate])
    db_session.add(job)
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    assert error.value.status_code == 409
    db_session.refresh(listing)
    assert listing.listing_images == []

    # Even when the content hash is consistent, a contradictory page ASIN is
    # not attachable under an ASIN-verified identity label.
    candidate["sha256"] = digest
    candidate["identity_evidence"]["quality_evidence"]["sha256"] = digest
    candidate["identity_evidence"]["page_asin"] = "B000000002"
    candidate["identity_state"] = "asin_verified"
    job.candidates_json = [candidate]
    db_session.commit()
    with pytest.raises(HTTPException) as page_error:
        attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    assert page_error.value.status_code == 409
    db_session.refresh(listing)
    assert listing.listing_images == []


def test_recovery_candidate_cannot_attach_to_a_different_linked_listing_or_revive_rejection(db_session):
    from app.api.vine_imports import attach_vine_image_recovery_candidate

    user = User(email=f"vine-wrong-listing-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Other model",
                      source_metadata={"asin": "B000000002"}, image_urls=[], listing_images=[])
    db_session.add(listing)
    db_session.flush()
    asset = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path="/tmp/wrong-listing.jpg",
                  image_metadata={"asin": "B000000001"})
    db_session.add(asset)
    db_session.flush()
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B000000001",
                               status="review_required", candidates_json=[{
                                   "image_id": asset.id, "operator_state": "pending_review",
                               }])
    db_session.add(job)
    db_session.commit()

    with pytest.raises(HTTPException, match="does not match the linked Vine listing"):
        attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    db_session.refresh(listing)
    assert listing.listing_images == []
    listing.source_metadata = {"asin": "B000000001"}
    job.candidates_json = [{"image_id": asset.id, "operator_state": "rejected"}]
    db_session.commit()
    with pytest.raises(HTTPException, match="Candidate was rejected"):
        attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    db_session.refresh(listing)
    assert listing.listing_images == []


def test_recovery_candidate_page_asin_alias_conflict_is_not_exact(db_session):
    from app.services.vine_image_recovery import candidate_media_identity

    job = VineImageRecoveryJob(asin="B000000001")
    candidate = {
        "identity_state": "manufacturer_model_match_review_required",
        "identity_evidence": {"requested_asin": "B000000001", "source_asin": "B000000002"},
    }
    image = Image(source_url=GOOD_TEST_URLS[0], local_path="/unused", image_metadata={})
    result = candidate_media_identity(job, candidate, image)
    assert result["page_asin"] == "B000000002"
    assert result["page_asin_mismatch"] is True
    assert result["attachable_for_review"] is False


def test_recovery_candidate_uses_candidate_listing_asin_before_shared_image_asin(db_session):
    from app.services.vine_image_recovery import candidate_media_identity

    job = VineImageRecoveryJob(asin="B000000001")
    candidate = {
        "source_url": GOOD_TEST_URLS[0],
        "identity_state": "asin_verified_variant_unverified",
        "identity_evidence": {"listing_asin": "B000000001", "source_asin": "B000000001"},
    }
    # Image rows are shared by content/source and may have originated from a
    # different listing. Candidate-specific evidence must win, while the page
    # ASIN remains independently checked for contradiction.
    image = Image(source_url=GOOD_TEST_URLS[0], local_path="/unused", image_metadata={"asin": "B000000009"})
    result = candidate_media_identity(job, candidate, image)
    assert result["requested_asin"] == "B000000001"
    assert result["stored_media_asin"] == "B000000009"
    assert result["matches_requested_asin"] is True
    assert result["attachable_for_review"] is True


def test_recovery_queue_reports_existing_gallery_association_without_mutating_job(db_session, tmp_path, monkeypatch):
    path, digest = _write_recovery_test_image(tmp_path, monkeypatch, "already-associated.jpg")
    user = User(email=f"vine-associated-view-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    public_path = "/media/already-associated.jpg"
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Associated product", status=ListingStatus.draft,
                      source_metadata={"asin": "B000000001"}, listing_images=[{"storage_path": public_path, "role": "gallery", "is_reference": True, "operator_state": "suggested", "metadata": {"rights_state": "unverified"}}],
                      image_urls=[public_path], marketplace_data={"marketplace_preflight": {"by_marketplace": {"ebay": {"status": "blocked", "blockers": [{"code": "EBAY_IMAGES_MISSING", "message": "Reference only"}]}}}})
    db_session.add(listing)
    db_session.flush()
    image = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(path), image_metadata={"asin": "B000000001", "sha256": digest})
    db_session.add(image)
    db_session.flush()
    candidate = {"image_id": image.id, "storage_path": public_path, "sha256": digest,
                 "identity_state": "asin_verified", "identity_evidence": {"requested_asin": "B000000001", "source_asin": "B000000001"}}
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B000000001", status="review_required", candidates_json=[candidate])
    db_session.add(job)
    db_session.commit()

    rows = list_vine_image_recovery_jobs(db=db_session, current_user=user)
    result = next(row for row in rows if row["id"] == job.id)
    assert result["listing"]["id"] == listing.id
    assert result["listing"]["ebay_blockers"][0]["code"] == "EBAY_IMAGES_MISSING"
    assert result["candidates"][0]["attached_in_listing"] is True
    assert result["candidates"][0]["attached_to_listing"] is True
    assert db_session.get(VineImageRecoveryJob, job.id).candidates_json[0].get("attached_to_listing") is None


def test_rejecting_attached_recovery_candidate_updates_review_state_and_requeues_preflight(db_session, tmp_path, monkeypatch):
    from app.api.vine_imports import reject_vine_image_recovery_candidate
    path, digest = _write_recovery_test_image(tmp_path, monkeypatch, "reject-attached.jpg")
    queued = []
    monkeypatch.setattr("app.api.vine_imports.queue_listing_marketplace_preflight", lambda listing_id, market, **kwargs: queued.append((listing_id, market)) or {"queued": True})
    user = User(email=f"vine-reject-attached-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    public_path = "/media/reject-attached.jpg"
    media_row = {"storage_path": public_path, "source_platform": "amazon", "role": "gallery", "is_primary": False,
                 "operator_state": "suggested", "is_reference": True, "metadata": {"rights_state": "unverified"}}
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Reject this candidate", status=ListingStatus.draft,
                      source_metadata={"asin": "B000000001"}, listing_images=[media_row], image_urls=[public_path],
                      marketplace_data={"marketplace_preflight": {"by_marketplace": {
                          "ebay": {"status": "blocked"}, "facebook": {"status": "blocked"}, "mercari": {"status": "ready"},
                      }}})
    db_session.add(listing)
    db_session.flush()
    image = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(path), image_metadata={"asin": "B000000001", "sha256": digest})
    db_session.add(image)
    db_session.flush()
    candidate = {"image_id": image.id, "storage_path": public_path, "operator_state": "pending_review", "attached_to_listing": True}
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B000000001", candidates_json=[candidate])
    db_session.add(job)
    db_session.commit()

    result = reject_vine_image_recovery_candidate(job.id, 0, db_session, user)
    db_session.refresh(listing)
    db_session.refresh(job)
    rejected = listing.listing_images[0]
    assert result["operator_state"] == "rejected"
    assert job.candidates_json[0]["operator_state"] == "rejected"
    assert rejected["operator_state"] == "rejected" and rejected["operator_rejected"] is True
    assert rejected["is_reference"] is True and rejected["metadata"]["rights_state"] == "unverified"
    assert "ebay" not in listing.marketplace_data["marketplace_preflight"]["by_marketplace"]
    assert "facebook" not in listing.marketplace_data["marketplace_preflight"]["by_marketplace"]
    assert "mercari" in listing.marketplace_data["marketplace_preflight"]["by_marketplace"]
    assert queued == [(listing.id, "ebay"), (listing.id, "facebook")]
    response = list_vine_image_recovery_jobs(db=db_session, current_user=user)
    returned = next(row for row in response if row["id"] == job.id)["candidates"][0]
    assert returned["operator_state"] == "rejected"


def test_recovery_candidate_file_must_exist_decode_and_match_stored_hash(db_session, tmp_path, monkeypatch):
    from app.api.vine_imports import attach_vine_image_recovery_candidate
    path, digest = _write_recovery_test_image(tmp_path, monkeypatch, "vanished.jpg")
    user = User(email=f"vine-missing-file-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="File check",
                      source_metadata={"asin": "B000000001"}, image_urls=[], listing_images=[])
    db_session.add(listing)
    db_session.flush()
    asset = Image(user_id=user.id, source_url=GOOD_TEST_URLS[0], local_path=str(path),
                  image_metadata={"asin": "B000000001", "sha256": digest})
    db_session.add(asset)
    db_session.flush()
    job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin="B000000001",
                               candidates_json=[{"image_id": asset.id, "storage_path": "/media/vanished.jpg",
                                                 "sha256": digest, "identity_state": "asin_verified",
                                                 "identity_evidence": {"requested_asin": "B000000001", "page_asin": "B000000001"}}])
    db_session.add(job)
    db_session.commit()
    path.unlink()
    with pytest.raises(HTTPException, match="Candidate file is missing"):
        attach_vine_image_recovery_candidate(job.id, 0, db_session, user)
    db_session.refresh(listing)
    assert listing.listing_images == []


def test_five_recovery_candidate_review_attachments_are_persistent_and_safe(db_session, tmp_path, monkeypatch):
    from app.api.vine_imports import attach_vine_image_recovery_candidate
    queued = []
    monkeypatch.setattr("app.api.vine_imports.queue_listing_marketplace_preflight", lambda listing_id, market, **kwargs: queued.append((listing_id, market)) or {"queued": True})
    user = User(email=f"vine-five-review-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    fixtures = []
    for index in range(5):
        asin = f"B0STAGE00{index}"
        path, digest = _write_recovery_test_image(tmp_path, monkeypatch, f"candidate-{index}.jpg")
        approved = {"storage_path": f"/media/approved-{index}.jpg", "role": "primary", "is_primary": True,
                    "operator_state": "approved", "is_reference": False, "display_order": 0}
        listing = Listing(user_id=user.id, source_type="amazon_vine", title=f"Staging product {index}",
                          status=ListingStatus.draft, source_metadata={"asin": asin}, image_urls=[approved["storage_path"]],
                          listing_images=[approved], marketplace_data={"marketplace_preflight": {"by_marketplace": {
                              "ebay": {"status": "ready", "blockers": []},
                              "facebook": {"status": "blocked", "blockers": [{"code": "FACEBOOK_CATEGORY_MISSING", "message": "Category required"}]},
                              "mercari": {"status": "ready", "blockers": []},
                          }}})
        db_session.add(listing)
        db_session.flush()
        asset = Image(user_id=user.id, source_url=f"https://m.media-amazon.com/images/I/{index}.jpg", local_path=str(path),
                      image_metadata={"asin": f"B0SHARED00{index}", "sha256": digest})
        db_session.add(asset)
        db_session.flush()
        candidate = {"image_id": asset.id, "storage_path": f"/media/candidate-{index}.jpg", "source_url": asset.source_url,
                     "source_page_url": f"https://www.amazon.com/dp/{asin}", "source_title": f"Staging product {index}",
                     "sha256": digest, "operator_state": "pending_review", "identity_state": "asin_verified_variant_unverified",
                     "identity_evidence": {"requested_asin": asin, "page_asin": asin, "quality_evidence": {"sha256": digest}}}
        job = VineImageRecoveryJob(user_id=user.id, listing_id=listing.id, asin=asin, status="review_required", candidates_json=[candidate])
        db_session.add(job)
        db_session.flush()
        fixtures.append((listing.id, job.id, approved["storage_path"], candidate["storage_path"], asin))
    db_session.commit()

    for listing_id, job_id, approved_path, candidate_path, asin in fixtures:
        listing = db_session.get(Listing, listing_id)
        result = attach_vine_image_recovery_candidate(job_id, 0, db_session, user)
        db_session.expire(listing)
        persisted = db_session.get(Listing, listing_id)
        assert result["image_review_state"] == "suggested"
        assert result["rights_state"] == "unverified"
        assert persisted.source_metadata["asin"] == asin
        assert len(persisted.listing_images) == 2
        assert persisted.listing_images[0]["storage_path"] == approved_path
        attached = next(row for row in persisted.listing_images if row["storage_path"] == candidate_path)
        assert attached["is_reference"] is True
        assert attached["operator_state"] == "suggested"
        assert attached["metadata"]["rights_state"] == "unverified"
        assert "ebay" not in (persisted.marketplace_data or {}).get("marketplace_preflight", {}).get("by_marketplace", {})
        assert "facebook" not in (persisted.marketplace_data or {}).get("marketplace_preflight", {}).get("by_marketplace", {})
        assert "mercari" in (persisted.marketplace_data or {}).get("marketplace_preflight", {}).get("by_marketplace", {})
    assert len([row for row in queued if row[1] == "ebay"]) == 5
    assert len([row for row in queued if row[1] == "facebook"]) == 5

def test_catalog_reference_candidate_attachment_is_idempotent_and_preserves_approved_gallery(db_session, tmp_path):
    from io import BytesIO
    from PIL import Image as PILImage
    from app.services.storage import LocalStorage
    from app.services.vine_catalog_reference import attach_catalog_reference_candidate

    user = User(email=f"vine-catalog-ref-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    original = {"storage_path": "/media/user-approved.jpg", "role": "primary", "operator_state": "approved", "is_reference": False, "display_order": 0}
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Brand Widget Model X1 Black", image_urls=["/media/user-approved.jpg"], listing_images=[original], source_metadata={"asin": "B000000001"})
    db_session.add(listing)
    db_session.flush()
    output = BytesIO()
    PILImage.new("RGB", (500, 500), (23, 45, 67)).save(output, format="JPEG")
    args = {
        "listing_id": listing.id, "data": output.getvalue(),
        "source_url": "https://cdn.example.test/widget-x1.jpg",
        "source_page_url": "https://brand.example.test/products/widget-x1",
        "source_title": "Brand Widget X1 Black",
        "source_platform": "official_manufacturer",
        "identity_state": "exact_model_match_review_required",
        "identity_evidence": {"brand": "Brand", "model": "X1", "color": "Black"},
        "storage": LocalStorage(str(tmp_path / "media")),
    }
    first = attach_catalog_reference_candidate(db_session, **args)
    db_session.commit()
    second = attach_catalog_reference_candidate(db_session, **args)
    db_session.commit()
    db_session.refresh(listing)

    assert first["storage_path"] == second["storage_path"]
    assert second["already_attached"] is True
    assert listing.image_urls[0] == "/media/user-approved.jpg"
    assert len(listing.image_urls) == 2
    assert len(listing.listing_images) == 2
    assert listing.listing_images[0] == original
    attached = listing.listing_images[1]
    assert attached["role"] == "gallery_candidate"
    assert attached["is_reference"] is True
    assert attached["seller_photographed"] is False
    assert attached["marketplace_approved"] is False
    assert attached["metadata"]["rights_state"] == "unverified"
    job = db_session.query(VineImageRecoveryJob).filter_by(user_id=user.id, asin="B000000001").one()
    assert job.status == "review_required"
    assert len(job.candidates_json) == 1


def test_catalog_reference_candidate_attachment_rejects_prime_hash(db_session, tmp_path):
    from io import BytesIO
    from PIL import Image as PILImage
    from app.services.storage import LocalStorage
    from app.services.vine_catalog_reference import attach_catalog_reference_candidate

    user = User(email=f"vine-catalog-prime-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Brand Widget", image_urls=[], listing_images=[], source_metadata={"asin": "B000000001"})
    db_session.add(listing)
    db_session.flush()
    output = BytesIO()
    PILImage.new("RGB", (400, 400), "white").save(output, format="JPEG")
    try:
        attach_catalog_reference_candidate(db_session, listing_id=listing.id, data=output.getvalue(),
            source_url="https://m.media-amazon.com/images/G/01/marketing/prime/2022primebrand/logos/prime_logo_rgb_prime_blue_master.png",
            source_page_url="https://brand.example.test/products/widget",
            source_title="Brand Widget", source_platform="official_manufacturer",
            identity_state="review_required", identity_evidence={"title": "Brand Widget"},
            storage=LocalStorage(str(tmp_path / "media")))
    except ValueError as exc:
        assert str(exc) == "image_rejected:confirmed_placeholder"
    else:
        raise AssertionError("known Prime logo must not be attached")


def test_vine_dimension_merge_respects_operator_locked_item_height():
    specifics = {"Item Height": "24 in", "Item Width": "10 in"}
    provenance = {}
    source = {"recovery": {"operator_locked_fields": ["item_specifics.Item Height"]}}
    _merge_dimension_specifics(specifics, provenance, {"dimensions": {"dimension_type": "product", "height": 18, "width": 9, "unit": "in"}}, source)
    assert specifics["Item Height"] == "24 in"
    assert specifics["Item Width"] == "10 in"
    assert "Item Width" not in provenance


def test_vine_category_paths_reject_source_noise_and_keep_verified_ids():
    category, method = suggest_category_from_text("Portable camping toilet with waste tank")
    assert method == "keyword_rules"
    assert "Portable Toilets" in category
    assert verified_category_id(category) == "181397"
    assert is_source_noise_category("Amazon > FG 1910 > FREE 30-day refund/replacement")


def test_fact_specifics_capacity_regex_handles_long_prose_without_backtracking():
    specifics = {}
    _apply_fact_specifics(
        specifics,
        {},
        {"feature_bullets": ["x " * 20000 + "6.6 gallon capacity"], "product_description": ""},
    )
    assert specifics["Capacity"] == "6.6 gallon"


def test_vine_enrichment_stages_do_not_treat_imported_images_as_product_text():
    item = VineImportItem(
        asin="B0STAGES01",
        product_name="Source-known Vine product",
        amazon_source_page_url="https://www.amazon.com/dp/B0STAGES01",
    )
    listing = Listing(
        source_type="amazon_vine",
        image_urls=["/media/amazon-vine/source-known.jpg"],
        listing_images=[{"storage_path": "/media/amazon-vine/source-known.jpg", "is_primary": True}],
        description="Source-known Vine product. Condition: New.",
        source_metadata={"vine_description_generation": {"source": "deterministic_verified_facts"}},
    )

    stages = _vine_enrichment_stages(
        item=item,
        listing=listing,
        facts={"title": item.product_name, "specifications": {"Type": "Kit"}},
    )

    assert stages["image_retrieval"]["state"] == "complete"
    assert stages["text_extraction"]["state"] == "inaccessible"
    assert stages["fact_normalization"]["verified_fact_count"] == 0
    assert stages["description_generation"]["state"] == "blocked_by_missing_source_facts"


def test_vine_image_reconciliation_preview_is_read_only_and_classifies_source_images(db_session):
    user = User(email=f"vine-preview-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="preview.csv", source_type="csv")
    db_session.add(batch)
    db_session.flush()
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", title="Boxed product",
        status=ListingStatus.draft, needs_review=False,
        image_urls=["https://images.example.test/asin-primary.jpg"],
        listing_images=[{"url": "https://images.example.test/asin-primary.jpg", "source_platform": "amazon", "is_reference": True, "operator_state": "approved"}],
        marketplace_data={"marketplace_preflight": {"by_marketplace": {"ebay": {"blockers": [{"code": "ACTUAL_PHOTOS_MISSING"}]}}}},
    )
    db_session.add(listing)
    db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, listing_id=listing.id, asin="B0PREVIEW01", media_status="fetched")
    db_session.add(item)
    db_session.commit()
    before_status, before_images = listing.status, list(listing.image_urls)

    report = VineImportService().preview_vine_image_reconciliation(db_session, user_id=user.id, batch_id=batch.id)

    assert report["dry_run"] is True
    assert report["records_inspected"] == 1
    assert report["attached_source_image_records"] == 1
    assert report["incorrect_approval_failures"] == 1
    assert report["items_eligible_for_draft_state_correction"] == 1
    assert listing.status == before_status
    assert listing.image_urls == before_images


def test_vine_shipping_profile_prefers_structured_amazon_package_evidence():
    service = VineImportService()
    profile = service._build_estimated_shipping_profile(
        VineImportItem(product_name="Small boxed tabletop game"),
        title="Small boxed tabletop game",
        amazon_facts={"weight": "16 oz", "dimensions": {"length": 9, "width": 7, "height": 3}},
    )
    assert profile["package_weight"] == 1.0
    assert profile["package_dimensions"] == {"length": 9, "width": 7, "height": 3}
    assert profile["estimated"] is False
    assert profile["estimated_fields"] == []
    assert profile["provenance"]["package_weight"] == "amazon_metadata"
    assert profile["provenance"]["package_dimensions"] == "amazon_metadata"


def test_taxonomy_leaf_resolver_returns_real_leaf_and_rejects_test_nodes():
    tree = {"rootCategoryNode": {"category": {"categoryId": "0", "categoryName": "Root"}, "childCategoryTreeNodes": [
        {"category": {"categoryId": "123", "categoryName": "Camping Toilets"}},
        {"category": {"categoryId": "999", "categoryName": "Test Category"}},
    ]}}
    result = resolve_taxonomy_leaf(tree, "portable camping toilet")
    assert result == {"category_id": "123", "category_path": "Camping Toilets", "method": "taxonomy_search"}


def test_vine_category_repair_uses_stored_facts_without_import_item_and_replaces_wrong_leaf(db_session):
    from sqlalchemy import text

    db_session.execute(text("""create table if not exists ebay_taxonomy_categories (
        marketplace text, category_tree_id text, category_tree_version text,
        category_id text, category_name text, parent_category_id text,
        leaf boolean, full_path text, depth integer
    )"""))
    categories = [
        ("EBAY_US", "0", "258172", "Foot Control Pedals", "Root > Business & Industrial > Welding > Foot Control Pedals", 5),
        ("EBAY_US", "0", "185056", "Smart Door Locks", "Root > Home & Garden > Doors & Door Hardware > Smart Door Locks", 4),
        ("EBAY_US", "0", "3709", "Laptop Docking Stations", "Root > Computers/Tablets & Networking > Laptop Docking Stations", 3),
        ("EBAY_US", "0", "44932", "USB Cables, Hubs & Adapters", "Root > Computers/Tablets & Networking > USB Cables, Hubs & Adapters", 3),
    ]
    for market, tree, cid, name, path, depth in categories:
        db_session.execute(text("insert into ebay_taxonomy_categories (marketplace, category_tree_id, category_tree_version, category_id, category_name, parent_category_id, leaf, full_path, depth) values (:m,:t,'134',:id,:name,null,true,:path,:depth)"), {"m": market, "t": tree, "id": cid, "name": name, "path": path, "depth": depth})
    user = User(email=f"vine-local-category-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", status=ListingStatus.PROCESSED,
        title="TT-Lock APP Smart Access Control System IP67 Waterproof RFID Fingerprint Card",
        category_id="258172", category_suggestion="Welding accessories",
        source_metadata={"amazon_product_facts": {"product_type": "Security"}},
    )
    db_session.add(listing)
    db_session.commit()

    changed = VineImportService()._resolve_vine_local_leaf(db_session, listing=listing, item=None)
    db_session.commit()
    assert changed is True
    assert listing.category_id == "185056"
    assert listing.source_metadata["category_validation"]["tree_id"] == "0"
    assert listing.source_metadata["category_validation"]["full_path"].endswith("Smart Door Locks")

    missing = Listing(
        user_id=user.id, source_type="amazon_vine", status=ListingStatus.draft,
        title="Surface Pro 7 Docking Station, 7-in-1 USB C Hub with 3 X USB 3.0 Ports",
        source_metadata={"amazon_product_facts": {"product_type": "Wireless Hub"}},
    )
    db_session.add(missing)
    db_session.commit()
    assert VineImportService()._resolve_vine_local_leaf(db_session, listing=missing, item=None) is True
    assert missing.category_id == "3709"


def test_vine_metadata_refresh_revalidates_existing_local_leaf_after_source_metadata_rebuild(db_session, monkeypatch):
    from sqlalchemy import text

    db_session.execute(text("""create table if not exists ebay_taxonomy_categories (
        marketplace text, category_tree_id text, category_tree_version text,
        category_id text, category_name text, parent_category_id text,
        leaf boolean, full_path text, depth integer
    )"""))
    db_session.execute(text("""insert into ebay_taxonomy_categories (marketplace, category_tree_id, category_tree_version, category_id, category_name, parent_category_id, leaf, full_path, depth) values ('EBAY_US','0','134','185056','Smart Door Locks',null,true,
        'Root > Home & Garden > Doors & Door Hardware > Smart Door Locks',4)"""))
    user = User(email=f"vine-local-proof-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="local-proof.xlsx", source_type="xlsx")
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status=ListingStatus.PROCESSED,
        title="Smart Door Lock",
        description="Existing factual product copy for a smart door lock.",
        category_id="185056",
        category_suggestion="Other > Needs category review",
        condition="New",
        listing_price=29.99,
        source_metadata={"amazon_product_facts": {"title": "Smart Door Lock", "current_price": 29.99}},
        marketplace_data={},
    )
    db_session.add_all([batch, listing])
    db_session.flush()
    item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B00LOCALPROOF",
        product_name="Smart Door Lock",
        category="Home Security",
        order_date=date(2026, 9, 1),
        eligibility_status="eligible",
        listing_id=listing.id,
    )
    db_session.add(item)
    db_session.commit()

    service = VineImportService()
    monkeypatch.setattr(service, "_generate_title", lambda product_name, amazon_facts=None: "Smart Door Lock")
    monkeypatch.setattr(service, "_generate_vine_original_description", lambda db, listing, item, facts: listing.description)
    monkeypatch.setattr(service, "_resolve_category", lambda item, amazon_facts=None: ("Other > Needs category review", "test_fallback"))
    monkeypatch.setattr(service, "_pricing_from_amazon", lambda item, amazon_facts=None: {"listing_price": 29.99})

    result = service.refresh_vine_listing_metadata(db_session, user_id=user.id, listing_ids=[listing.id])
    refreshed = db_session.get(Listing, listing.id)

    assert result["updated"] == 1
    assert refreshed.category_id == "185056"
    validation = refreshed.source_metadata["category_validation"]
    assert validation["status"] == "valid_local"
    assert validation["marketplace"] == "EBAY_US"
    assert validation["tree_id"] == "0"
    assert validation["tree_version"] == "134"
    assert validation["full_path"].endswith("Smart Door Locks")


def test_vine_metadata_refresh_persists_motors_preflight_block_and_never_promotes(db_session, monkeypatch):
    from sqlalchemy import text
    from app.services.marketplace_preflight import MarketplacePreflightService

    db_session.execute(text("""create table if not exists ebay_taxonomy_categories (
        marketplace text, category_tree_id text, category_tree_version text,
        category_id text, category_name text, parent_category_id text,
        leaf boolean, full_path text, depth integer
    )"""))
    path = "Root > Root > eBay Motors > Parts & Accessories > RV, Trailer & Camper Parts & Accessories > Satellite & TV Technology > Satellite Mounting Plates"
    db_session.execute(text("insert into ebay_taxonomy_categories (marketplace, category_tree_id, category_tree_version, category_id, category_name, parent_category_id, leaf, full_path, depth) values ('EBAY_MOTORS_US','100','83','261484','Satellite Mounting Plates',null,true,:path,6)"), {"path": path})
    user = User(email=f"vine-motors-preflight-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="motors-vine.xlsx", source_type="xlsx")
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", status=ListingStatus.PROCESSED,
        processing_state="retry", needs_review=False,
        title="Clamp Mount for Starlink Mini Pole Clamp for RV Boat Pipe Adapters",
        description="Clamp mount for the Starlink Mini with a pole attachment for an RV or boat.",
        canonical_description="Clamp mount for the Starlink Mini with a pole attachment for an RV or boat.",
        category_id="261484", category_suggestion="Satellite Mounting Plates",
        listing_price=49.99, suggested_price=49.99, condition="New",
        image_urls=["/media/starlink-clamp.jpg"],
        listing_images=[{"storage_path":"/media/starlink-clamp.jpg","operator_state":"approved","role":"primary","is_reference":False}],
        condition_data={"operator_review_required":False,"condition_bucket":"new_in_box"},
        shipping_profile={"package_weight":"2 lb","package_dimensions":{"length":8,"width":6,"height":4},"manual_measurement_needed":False},
        source_metadata={"amazon_product_facts":{"title":"Clamp Mount for Starlink Mini Pole Clamp for RV Boat Pipe Adapters","feature_bullets":["Pole clamp for mounting a Starlink Mini"],"specifications":{"Brand":"Example"}}},
        marketplace_data={},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id,user_id=user.id,asin="B0MOTORSTEST",product_name=listing.title,order_date=date(2026,9,1),eligibility_status="eligible",listing_id=listing.id)
    db_session.add(item); db_session.commit()

    service = VineImportService()
    monkeypatch.setattr(service,"_generate_title",lambda product_name,amazon_facts=None: product_name)
    monkeypatch.setattr(service,"_generate_vine_original_description",lambda db,listing,item,facts: listing.description)
    monkeypatch.setattr(service,"_resolve_category",lambda item,amazon_facts=None: ("Satellite Mounting Plates","test_local"))
    monkeypatch.setattr(service,"_pricing_from_amazon",lambda item,amazon_facts=None: {"listing_price":49.99})
    reason = "This eBay Motors category requires the Trading API listing path; the current Inventory API publisher cannot create it safely."
    monkeypatch.setattr(MarketplacePreflightService,"preflight_listing",lambda self,db,listing,marketplace,**kwargs:{"marketplace":"ebay","status":"blocked","blockers":[{"code":"EBAY_MOTORS_TRADING_API_REQUIRED","message":reason}],"warnings":[]})

    service.refresh_vine_listing_metadata(db_session,user_id=user.id,listing_ids=[listing.id])
    db_session.refresh(listing)

    cached=(listing.marketplace_data or {}).get("marketplace_preflight",{}).get("by_marketplace",{}).get("ebay",{})
    assert cached.get("blocker_codes")==["EBAY_MOTORS_TRADING_API_REQUIRED"]
    assert listing.needs_review is False
    assert listing.processing_state=="needs_attention", (listing.processing_state, listing.processing_blocking_reason, listing.source_metadata.get("category_validation"), cached)
    assert listing.processing_blocking_reason==reason


def test_vine_metadata_refresh_keeps_restricted_cigarette_tubes_in_policy_attention(db_session, monkeypatch):
    from sqlalchemy import text
    from app.services.marketplace_preflight import MarketplacePreflightService

    db_session.execute(text("""create table if not exists ebay_taxonomy_categories (
        marketplace text, category_tree_id text, category_tree_version text,
        category_id text, category_name text, parent_category_id text,
        leaf boolean, full_path text, depth integer
    )"""))
    user = User(email=f"vine-tobacco-policy-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="tobacco-vine.xlsx", source_type="xlsx")
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", status=ListingStatus.PROCESSED,
        processing_state="retry", needs_review=False, restricted_review_required=True,
        restricted_reasons=["tobacco"], marketplace_allowed_status="manual_review_required",
        title="HotRod Cigarette Tubes Super Menthol", description="Verified product facts.",
        category_id="178040", category_suggestion="Tobacco > Cigarette Making Supplies",
        listing_price=29.99, condition="New",
        source_metadata={"amazon_product_facts":{"title":"HotRod Cigarette Tubes Super Menthol","product_type":"Tobacco","current_price":29.99}},
        marketplace_data={},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id,user_id=user.id,asin="B0CIGARETTE",product_name=listing.title,order_date=date(2026,9,1),eligibility_status="eligible",listing_id=listing.id)
    db_session.add(item); db_session.commit()

    service = VineImportService()
    monkeypatch.setattr(service,"_generate_title",lambda product_name,amazon_facts=None: product_name)
    monkeypatch.setattr(service,"_generate_vine_original_description",lambda db,listing,item,facts: listing.description)
    monkeypatch.setattr(service,"_resolve_category",lambda item,amazon_facts=None: ("Tobacco > Cigarette Making Supplies","test_policy_review"))
    monkeypatch.setattr(service,"_pricing_from_amazon",lambda item,amazon_facts=None: {"listing_price":29.99})
    monkeypatch.setattr(MarketplacePreflightService,"preflight_listing",lambda self,db,listing,marketplace,**kwargs:{"marketplace":"ebay","status":"blocked","blockers":[],"warnings":[]})

    service.refresh_vine_listing_metadata(db_session,user_id=user.id,listing_ids=[listing.id])
    db_session.refresh(listing)

    assert listing.processing_state == "needs_attention"
    assert listing.needs_review is False
    assert listing.processing_error_stage == "policy_review"
    assert "tobacco" in listing.processing_blocking_reason
    assert listing.category_id is None
    assert listing.source_metadata["category_validation"]["status"] == "policy_review_required"


def test_vine_resolver_does_not_bless_known_colliding_local_category_id(db_session):
    from sqlalchemy import text

    db_session.execute(text("""create table if not exists ebay_taxonomy_categories (
        marketplace text, category_tree_id text, category_tree_version text,
        category_id text, category_name text, parent_category_id text,
        leaf boolean, full_path text, depth integer
    )"""))
    db_session.execute(text("""insert into ebay_taxonomy_categories (marketplace, category_tree_id, category_tree_version, category_id, category_name, parent_category_id, leaf, full_path, depth) values ('EBAY_US','0','134','48618','Battery Chargers',null,true,
        'Root > Consumer Electronics > Multipurpose Batteries & Power > Battery Chargers',4)"""))
    user = User(email=f"vine-colliding-category-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status=ListingStatus.PROCESSED,
        title="Smart Caregiver Wireless Pull Cord Call Button & Alert Monitor for Elderly",
        category_id="48618",
        category_suggestion="Health & Beauty > Medical, Mobility & Disability Equipment",
        source_metadata={"amazon_product_facts": {"product_type": "Caregiver Alert Button"}},
    )
    db_session.add(listing)
    db_session.commit()

    changed = VineImportService()._resolve_vine_local_leaf(db_session, listing=listing, item=None)

    assert changed is False
    assert listing.category_id == "48618"
    assert listing.category_suggestion == "Health & Beauty > Medical, Mobility & Disability Equipment"
    assert "category_validation" not in listing.source_metadata


@pytest.mark.parametrize(
    ("label", "value", "expected"),
    [
        ("Item Dimensions L x W x H", "12 x 18 x 24 inches", (12.0, 18.0, 24.0, "item")),
        ("Product Dimensions", '12\" L x 18\" W x 24\" H', (12.0, 18.0, 24.0, "product")),
        ("Package Dimensions", "30 x 20 x 10 cm", (30.0, 20.0, 10.0, "package")),
        ("Dimensions", "1.5 x 2.25 x 3 ft", (1.5, 2.25, 3.0, "product")),
    ],
)
def test_amazon_dimension_formats_are_normalized(label, value, expected):
    html = f'<span id="productTitle">Test Product</span><table><tr><th>{label}</th><td>{value}</td></tr></table>'
    facts = _extract_amazon_product_facts(html)
    dimensions = facts["dimensions"]
    assert (dimensions["length"], dimensions["width"], dimensions["height"], dimensions["dimension_type"]) == expected
    assert dimensions["raw_text"] == value


def test_amazon_offer_price_keeps_cents_and_ignores_struck_and_unrelated_prices():
    html = '''
    <span id="productTitle">ASIN-bound item</span>
    <div id="corePriceDisplay_desktop_feature_div">
      <span class="a-price a-text-price"><span class="a-offscreen">$59.99</span></span>
      <span class="a-price"><span class="a-offscreen">$45.99</span><span class="a-price-whole">45</span><span class="a-price-fraction">99</span></span>
    </div>
    <div class="protection-plan"><span class="a-offscreen">$9.99</span></div>
    <script type="application/json">{"price":"3.49"}</script>
    '''

    facts = _extract_amazon_product_facts(html)

    assert facts["current_price"] == 45.99
    assert facts["price_source"] == "asin_product_offer_widget_v2"


def test_amazon_pagewide_price_json_is_not_treated_as_current_offer():
    facts = _extract_amazon_product_facts('<span id="productTitle">ASIN-bound item</span><script>{"price":"9.99"}</script>')

    assert facts["current_price"] is None
    assert facts["price_source"] is None


def test_vine_normalization_rejects_mislabeled_capacity_values_but_keeps_real_units():
    facts = _clean_amazon_facts({
        "capacity": "802.3a",
        "specifications": {"Capacity": "360 A", "Supported Capacity": "15, 21, 28, and 36 gallon"},
    })

    assert facts["capacity"] == ""
    assert "Capacity" not in facts["specifications"]
    assert facts["untrusted_specifications"]["Capacity"] == "360 A"
    assert facts["specifications"]["Supported Capacity"] == "15, 21, 28, and 36 gallon"


def test_vine_specifics_remove_scraped_placeholders_and_preserve_useful_facts():
    specifics = {
        "Brand": "Everlast",
        "Size": "M",
        "Customer Reviews": "4.6 var dpAcrHasRegisteredArcLinkClickAction",
        "Best Sellers Rank": "#12 in Boxing",
        "Javascript": "p.when('x')",
        "Optional Field": "Does Not Apply",
    }
    provenance = {key: "amazon_product_page" for key in specifics}

    _remove_vine_specific_noise(specifics, provenance)

    assert specifics == {"Brand": "Everlast", "Size": "M"}
    assert set(provenance) == {"Brand", "Size"}


def test_vine_description_fallback_prioritizes_apparel_facts_over_size_rows():
    item = VineImportItem(product_name="Mens Varsity Jacket - Letterman Bomber Style Baseball Jackets For Men", asin="B0APPAREL1")
    facts = {
        "title": item.product_name,
        "brand": "Decrum",
        "specifications": {
            "Brand Size": "Chest (in)", "XS": "33 - 34", "S": "35 - 37", "M": "38 - 40",
            "L": "42 - 44", "XL": "46 - 48", "XXL": "50 - 52", "XXXL": "53 - 55",
            "Material": "Fleece", "Color": "Black", "Sleeve Type": "Long Sleeve",
            "Fit Type": "Regular", "Collar Style": "Banded Collar", "Closure Type": "Button",
            "Lining Description": "Polyester", "Product Care Instructions": "Machine Wash",
        },
    }

    description = VineImportService()._rewrite_amazon_description(item, amazon_facts=facts)

    assert "Sleeve Type: Long Sleeve" in description
    assert "Fit Type: Regular" in description
    assert "Closure Type: Button" in description
    assert "Product Care Instructions: Machine Wash" in description


def test_vine_fallback_does_not_copy_source_product_prose():
    item = VineImportItem(product_name="Nilight RV Bumper Tote Tank Carrier", asin="B0TEST2141")
    source_sentence = "This carrier provides a secure and convenient way to transport a portable tote tank on a square RV bumper."
    description = VineImportService()._generate_description(item, amazon_facts={"title": item.product_name, "product_description": source_sentence, "brand": "Nilight", "capacity": "15 gallons"})
    assert source_sentence not in description
    assert "Nilight" in description
    assert "15 gallons" in description
    assert description_source_similarity(description, [source_sentence]) < 1.0


def test_vine_description_quality_does_not_count_truncated_title_tail_as_copy():
    full_title = "2026 Upgraded Automatic Ironing Machine, Hands-Free Wrinkle Remover for Shirts, Pants, Jackets and Shoes, Inflatable Shirt Ironing Machine for Apartments and Business Travel, Gentle On All Fabrics"
    listing_title = full_title[:80]
    title_only_description = f"{full_title}\n\nCondition: New."

    assert not VineImportService._vine_description_is_usable(
        title_only_description,
        listing_title,
        {"title": full_title},
    )


def test_vine_hydrates_durable_specifics_and_uses_original_structured_fallback(monkeypatch):
    from app.services.listing_ai import ListingAIService

    item = VineImportItem(
        product_name="Automatic Indoor Plant Waterer, 49FT Drip Irrigation Kit for 15 Pots",
        asin="B0TEST2170",
    )
    listing = Listing(
        user_id=1,
        source_type="amazon_vine",
        title=item.product_name,
        item_specifics={
            "Brand": "Unbranded", "Model": "B0TEST2170", "Type": "Replacement Part",
            "Brand Name": "HEKIWAY", "Model Name": "SN15", "Hose Length": "49 feet",
            "Scheduled irrigation": "Yes", "Customer Reviews": "4.6 var dpAcrHasRegisteredArcLinkClickAction",
        },
    )
    source_sentence = "Choose this Wi-Fi drip system for simple watering while you travel and enjoy complete peace of mind."
    facts = {"product_description": source_sentence, "current_price": 29.0, "feature_bullets": [source_sentence]}
    service = VineImportService()
    hydrated = service._hydrate_vine_facts(facts, item=item, listing=listing)
    assert hydrated["brand"] == "HEKIWAY"
    assert hydrated["model"] == "SN15"
    assert hydrated["weight"] == ""
    assert hydrated["specifications"]["Hose Length"] == "49 feet"
    assert "Customer Reviews" not in hydrated["specifications"]

    monkeypatch.setattr(ListingAIService, "generate", lambda *args, **kwargs: {
        "description": "generic fallback that must not be used", "generation_source": "fallback"
    })
    description = service._generate_vine_original_description(None, listing=listing, item=item, facts=hydrated)
    assert source_sentence not in description
    assert "HEKIWAY" in description and "SN15" in description and "49 feet" in description
    assert "var dpAcrHasRegisteredArcLinkClickAction" not in description
    assert service._vine_description_is_usable(description, listing.title, hydrated)


def test_vine_provider_original_description_is_preserved_when_substantive(monkeypatch):
    from app.services.listing_ai import ListingAIService

    item = VineImportItem(product_name="Compact PoE Splitter", asin="B0TESTPOE01")
    listing = Listing(user_id=1, source_type="amazon_vine", title=item.product_name, item_specifics={})
    facts = {
        "title": item.product_name,
        "brand": "Network Works",
        "feature_bullets": ["This compact device separates data and power over one cable."],
        "specifications": {"Port Configuration": "1 input, 2 outputs", "Network Speed": "Gigabit"},
    }
    original = "A compact Gigabit PoE splitter with one input and two outputs. Confirm standards and power requirements for the connected equipment before installation."
    generated = "Power and data travel through a compact Gigabit PoE splitter built for practical network installations. Its single input feeds two outputs, helping organize compatible equipment connections. Check the required standards and power limits for attached devices before setup."
    monkeypatch.setattr(ListingAIService, "generate", lambda *args, **kwargs: {"description": generated, "generation_source": "openai"})
    result = VineImportService()._generate_vine_original_description(None, listing=listing, item=item, facts=facts)
    assert result != original
    assert result == generated
    assert "Gigabit" in result and "input" in result and "outputs" in result
    assert listing.source_metadata["vine_description_generation"]["source"] == "openai"


def test_vine_fallback_records_ai_outcome_without_claiming_model_rewrite(monkeypatch):
    from app.services.listing_ai import ListingAIService

    item = VineImportItem(product_name="Compact PoE Splitter", asin="B0TESTPOE02")
    listing = Listing(user_id=1, source_type="amazon_vine", title=item.product_name, item_specifics={})
    facts = {
        "brand": "Network Works",
        "feature_bullets": ["Separates data and power over one cable."],
        "specifications": {"Port Configuration": "1 input, 2 outputs", "Network Speed": "Gigabit"},
    }
    generated = {
        "description": "short provider response",
        "generation_source": "openai_with_evidence_fallback",
        "ai_metadata": {
            "validation_status": "validated",
            "description_quality_gate": "fallback_evidence_composer",
            "budget_status": "RESERVED",
            "request_id": "req-safe-id",
            "error": "raw provider text must not be copied",
        },
    }
    monkeypatch.setattr(ListingAIService, "generate", lambda *args, **kwargs: generated)

    result = VineImportService()._generate_vine_original_description(None, listing=listing, item=item, facts=facts)

    provenance = listing.source_metadata["vine_description_generation"]
    assert result and result != generated["description"]
    assert provenance["source"] == "deterministic_fallback"
    assert provenance["generation_source"] == "openai_with_evidence_fallback"
    assert provenance["provider_outcome"] == "listing_ai_quality_gate_fallback"
    assert provenance["ai_outcome"]["description_quality_gate"] == "fallback_evidence_composer"
    assert provenance["fallback_quality"] == "reviewable"
    assert "error" not in provenance["ai_outcome"]


def test_vine_deterministic_fallback_uses_structured_facts_without_copying_source_bullets():
    item = VineImportItem(product_name="Dual-Head Waterproof Bikini Trimmer", asin="B0TESTTRIM01")
    listing = Listing(user_id=1, source_type="amazon_vine", title=item.product_name, item_specifics={})
    source_bullet = (
        "Smooth and painless hair removal with a precision ceramic blade that glides over delicate areas "
        "and leaves skin feeling soft after every use."
    )
    facts = {
        "title": item.product_name,
        "product_type": "Bikini Trimmer",
        "feature_bullets": [source_bullet],
        "specifications": {
            "Power Source": "Rechargeable battery",
            "Water Resistance": "IPX7 waterproof",
            "Head Configuration": "Dual head",
            "Blade Material": "Ceramic",
            "Usage Area": "Bikini line and body",
            "Charging Method": "USB-C",
        },
    }

    generated = VineImportService()._rewrite_amazon_description(item, amazon_facts=facts)

    assert source_bullet not in generated
    assert "Rechargeable battery" in generated and "IPX7 waterproof" in generated
    assert not VineImportService._description_source_copy(generated, facts)


def test_partial_amazon_refresh_merges_instead_of_erasing_durable_specifics():
    facts = _merge_amazon_fact_evidence(
        {"brand": "Durable Co", "specifications": {"Material": "Steel", "Capacity": "40 lb"}, "feature_bullets": ["Durable structured claim"]},
        {"current_price": 12.5, "specifications": {"Color": "Black"}, "feature_bullets": []},
    )
    assert facts["brand"] == "Durable Co"
    assert facts["specifications"] == {"Material": "Steel", "Capacity": "40 lb", "Color": "Black"}
    assert facts["feature_bullets"] == ["Durable structured claim"]
    assert facts["current_price"] == 12.5


def _xlsx_sheet_xml(rows):
    def cell_ref(col_idx, row_idx):
        letters = ""
        value = col_idx + 1
        while value:
            value, remainder = divmod(value - 1, 26)
            letters = chr(65 + remainder) + letters
        return f"{letters}{row_idx}"

    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        "<sheetData>",
    ]
    for row_idx, row in enumerate(rows, start=1):
        lines.append(f'<row r="{row_idx}">')
        for col_idx, value in enumerate(row):
            if value is None:
                continue
            ref = cell_ref(col_idx, row_idx)
            if isinstance(value, (int, float)):
                lines.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                text = str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                lines.append(f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>')
        lines.append("</row>")
    lines.extend(["</sheetData>", "</worksheet>"])
    return "\n".join(lines)


def build_sample_xlsx(extra_rows=None):
    rows = [
        ["Amazon Vine Itemized Report"],
        ["Generated for internal testing"],
        [None],
        ["Order Number", "ASIN", "Product Name", "Order Type", "Order Date", "Shipped Date", "Cancelled Date", "Estimated Tax Value"],
        ["111-2222222-3333333", "B000TEST01", "Desk Lamp", "ORDER", "01/01/2025", "01/03/2025", "", 19.99],
        ["111-2222222-3333333", "B000TEST01", "Desk Lamp", "CANCELLATION", "01/01/2025", "01/03/2025", "01/04/2025", -19.99],
        ["444-5555555-6666666", "B000TEST02", "RFID Copier Tool", "ORDER", "12/15/2025", "12/16/2025", "", 39.99],
        ["777-\n8888888-\n9999999", "B000TEST03", "Shelf Organizer", "ORDER", "02/10/2025", "", "", 14.5],
    ]
    if extra_rows:
        rows.extend(extra_rows)
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as workbook:
        workbook.writestr(
            "[Content_Types].xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>""",
        )
        workbook.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""",
        )
        workbook.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="2025" sheetId="1" r:id="rId1"/>
  </sheets>
</workbook>""",
        )
        workbook.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>""",
        )
        workbook.writestr("xl/worksheets/sheet1.xml", _xlsx_sheet_xml(rows))
    return buffer.getvalue()


def build_sample_pdf():
    lines = [
        "Amazon Vine Itemized Report",
        "Order Number ASIN Product Name Order Type Order Date Shipped Date Cancelled Date Estimated Tax Value",
        "111-2222222-3333333 B000TEST01 Desk Lamp ORDER 01/01/2025 01/03/2025 19.99",
        "444-5555555-6666666 B000TEST02 RFID Copier",
        "Tool ORDER 12/15/2025 12/16/2025 39.99",
    ]
    content_lines = ["BT", "/F1 10 Tf", "72 740 Td"]
    for index, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if index == 0:
            content_lines.append(f"({escaped}) Tj")
        else:
            content_lines.append("0 -16 Td")
            content_lines.append(f"({escaped}) Tj")
    content_lines.append("ET")
    content = "\n".join(content_lines).encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >> endobj\n",
        f"4 0 obj << /Length {len(content)} >> stream\n".encode("latin-1") + content + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    buffer = BytesIO()
    buffer.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buffer.tell())
        buffer.write(obj)
    xref_start = buffer.tell()
    buffer.write(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    buffer.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buffer.write(f"{offset:010d} 00000 n \n".encode("latin-1"))
    buffer.write(
        f"""trailer << /Size {len(objects) + 1} /Root 1 0 R >>
startxref
{xref_start}
%%EOF
""".encode("latin-1")
    )
    return buffer.getvalue()


def build_sample_csv():
    return (
        "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
        "Desk Lamp,B000CSV001,01/01/2025,123-1234567-1234567,Acme,Lighting,ordered,07/01/2025,https://www.amazon.com/dp/B000CSV001,19.99\n"
    ).encode("utf-8")


def _write_cached_media_file(tmp_path, relative_path: str) -> str:
    target = tmp_path / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image as PILImage
    PILImage.new("RGB", (320, 320), "white").save(target, format="JPEG")
    return f"/media/{relative_path}"


def test_xlsx_header_detection_and_field_extraction():
    rows = parse_vine_xlsx(build_sample_xlsx(), reference_date=date(2026, 5, 5))
    assert len(rows) == 4
    assert rows[0].order_number == "111-2222222-3333333"
    assert rows[0].asin == "B000TEST01"
    assert rows[0].product_name == "Desk Lamp"
    assert rows[0].order_type == "ORDER"
    assert rows[0].order_date.isoformat() == "2025-01-01"
    assert rows[0].shipped_date.isoformat() == "2025-01-03"
    assert rows[0].estimated_tax_value == 19.99


def test_dynamic_header_detection_and_multiline_order_numbers():
    rows = parse_vine_xlsx(build_sample_xlsx(), reference_date=date(2026, 5, 5))
    multiline = next(row for row in rows if row.asin == "B000TEST03")
    assert multiline.order_number == "777-8888888-9999999"


def test_xlsx_footer_rows_are_skipped():
    rows = parse_vine_xlsx(
        build_sample_xlsx(
            extra_rows=[
                ["Does the total value change if I have to cancel an order because I can't review it?"],
                ["Yes, if you have to cancel a Vine order because you cannot review it, we may deduct the value."],
            ]
        ),
        reference_date=date(2026, 5, 5),
    )
    assert len(rows) == 4


def test_order_and_cancellation_rows_mark_cancelled():
    rows = parse_vine_xlsx(build_sample_xlsx(), reference_date=date(2026, 5, 5))
    order_row = next(row for row in rows if row.order_type == "ORDER" and row.asin == "B000TEST01")
    cancel_row = next(row for row in rows if row.order_type == "CANCELLATION")
    assert cancel_row.estimated_tax_value == -19.99
    assert order_row.eligibility_status == "cancelled"


def test_eligibility_uses_shipped_date_then_order_date():
    eligible_after, status = calculate_vine_eligibility(
        {
            "order_number": "1",
            "asin": "B000TEST99",
            "product_name": "Desk Lamp",
            "order_type": "ORDER",
            "order_date": date(2025, 1, 1),
            "shipped_date": date(2025, 1, 3),
            "cancelled_date": None,
        },
        reference_date=date(2026, 5, 5),
    )
    assert eligible_after.isoformat() == "2025-07-03"
    assert status == "eligible"

    eligible_after, status = calculate_vine_eligibility(
        {
            "order_number": "1",
            "asin": "B000TEST98",
            "product_name": "Shelf Organizer",
            "order_type": "ORDER",
            "order_date": date(2025, 2, 10),
            "shipped_date": None,
            "cancelled_date": None,
        },
        reference_date=date(2026, 5, 5),
    )
    assert eligible_after.isoformat() == "2025-08-10"
    assert status == "eligible"


def test_december_rows_lock_before_eligible_after():
    rows = parse_vine_xlsx(build_sample_xlsx(), reference_date=date(2026, 5, 5))
    december_row = next(row for row in rows if row.asin == "B000TEST02")
    assert december_row.eligible_after.isoformat() == "2026-06-16"
    assert december_row.eligibility_status == "locked_until_2026-06-16"


def test_pdf_parser_marks_rows_for_review():
    rows = parse_vine_pdf(build_sample_pdf(), reference_date=date(2026, 5, 5))
    assert len(rows) == 2
    assert all("Require preflight review before draft creation" in row.parse_warnings for row in rows)
    assert any("PDF fallback parse" in row.parse_warnings for row in rows)
    assert rows[1].product_name.startswith("RFID Copier Tool")


def test_csv_parser_maps_common_alias_headers():
    rows = parse_vine_csv(build_sample_csv(), reference_date=date(2026, 5, 5))
    assert len(rows) == 1
    row = rows[0]
    assert row.product_name == "Desk Lamp"
    assert row.asin == "B000CSV001"
    assert row.brand == "Acme"
    assert row.category == "Lighting"
    assert row.item_url == "https://www.amazon.com/dp/B000CSV001"


def test_policy_flags_restricted_keywords():
    result = review_vine_product("RFID Copier Tool with hidden camera and lithium battery")
    assert result.restricted_review_required is True
    assert "rfid-security" in result.restricted_reasons
    assert "surveillance" in result.restricted_reasons
    assert "battery-hazmat" in result.restricted_reasons


def test_policy_does_not_treat_bms_protection_board_as_battery_hazmat():
    result = review_vine_product("8S-14S 150A Lithium BMS Protection Board Hardware")
    assert "battery-hazmat" not in result.restricted_reasons
    assert result.marketplace_allowed_status == "allowed"


def test_policy_still_flags_lithium_replacement_battery_pack():
    result = review_vine_product("GreenWorks 40V lithium replacement battery pack")
    assert "battery-hazmat" in result.restricted_reasons


def test_media_fetch_failure_does_not_fail_import(monkeypatch, db_session):
    user = User(email=f"media-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    batch = VineImportService().create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )

    monkeypatch.setattr(
        "app.services.amazon_media.AmazonProductMediaProvider.lookup_by_asin",
        lambda self, asin, **kwargs: {"status": "blocked", "local_asset_ids": []},
    )
    result = VineImportService().fetch_media(
        db_session,
        batch=batch,
        item_ids=[item.id for item in db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).all()],
    )
    assert (result.get("blocked", 0) + result.get("manual_review_needed", 0)) >= 1


def test_cached_media_url_lookup_is_safe_when_cache_missing_or_partial(db_session, monkeypatch, tmp_path):
    service = VineImportService()
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    assert service._lookup_cached_media_urls(db_session, None) == []
    assert service._lookup_cached_media_urls(db_session, "B000MISS00") == []

    db_session.add(
        ProductMediaCache(
            asin="B000TEST10",
            marketplace_region="US",
            primary_image_url=_write_cached_media_file(tmp_path, "primary.jpg"),
        )
    )
    db_session.commit()
    assert service._lookup_cached_media_urls(db_session, "B000TEST10") == ["/media/primary.jpg"]


def test_cached_media_url_lookup_skips_missing_local_media(db_session, monkeypatch, tmp_path):
    service = VineImportService()
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    db_session.add(
        ProductMediaCache(
            asin="B000MISS11",
            marketplace_region="US",
            fetch_status="fetched",
            primary_image_url="/media/amazon-vine/missing-primary.jpg",
            gallery_image_urls_json=["/media/amazon-vine/missing-gallery.jpg"],
        )
    )
    db_session.commit()
    assert service._lookup_cached_media_urls(db_session, "B000MISS11") == []


def test_amazon_media_provider_uses_owner_user_and_region(monkeypatch, db_session):
    user = User(email=f"media-owner-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    provider = AmazonProductMediaProvider(db_session, owner_user_id=user.id)
    assert provider.get_product_url("B000TEST01", region="CA") == "https://www.amazon.ca/dp/B000TEST01"
    assert provider.get_product_url("B000TEST01", region="UK") == "https://www.amazon.co.uk/dp/B000TEST01"

    class FakeResponse:
        status_code = 200
        text = '<div id="imgTagWrapperId"><img id="landingImage" data-old-hires="https://m.media-amazon.com/images/I/primary.jpg" /></div>'

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def get(self, url):
            return FakeResponse()

    monkeypatch.setattr("app.services.amazon_media.httpx.Client", FakeClient)
    from io import BytesIO
    from PIL import Image as PILImage
    fake_image = BytesIO()
    PILImage.new("RGB", (400, 400), "white").save(fake_image, format="JPEG")
    monkeypatch.setattr("app.services.amazon_media.fetch_candidate_image", lambda url: (fake_image.getvalue(), {"evidence": {"format": "JPEG", "dimensions": [400, 400]}}))
    monkeypatch.setattr(
        provider.storage,
        "save_bytes",
        lambda data, extension=".jpg", prefix="amazon-vine": f"/tmp/storage/{prefix}/cached.jpg",
    )

    result = provider._lookup_from_product_page("B000TEST01")
    images = db_session.query(Image).filter(Image.user_id == user.id).all()
    assert result["status"] == "fetched"
    assert result["gallery_image_urls"] == ["/media/amazon-vine/cached.jpg"]
    assert len(images) == 1
    assert images[0].user_id == user.id


def test_amazon_media_provider_extracts_dynamic_product_gallery(monkeypatch, db_session):
    from app.services.amazon_media import _extract_amazon_product_images

    html = '''<div id="imgTagWrapperId"><img id="landingImage"
      data-old-hires="https://m.media-amazon.com/images/I/primary.jpg"
      data-a-dynamic-image="{&quot;https://m.media-amazon.com/images/I/primary.jpg&quot;:[1000,1000],&quot;https://m.media-amazon.com/images/I/alternate.jpg&quot;:[1200,900]}" /></div>'''
    assert _extract_amazon_product_images(html) == [
        "https://m.media-amazon.com/images/I/primary.jpg",
        "https://m.media-amazon.com/images/I/alternate.jpg",
    ]
    single_quoted = "<img id='landingImage' data-a-dynamic-image='{\"https://m.media-amazon.com/images/I/single.jpg\":[100,100]}' />"
    assert _extract_amazon_product_images(single_quoted) == ["https://m.media-amazon.com/images/I/single.jpg"]


def test_image_quality_flags_generic_logo_and_tracking_asset_paths():
    from io import BytesIO
    from PIL import Image as PILImage
    from app.services.image_quality import validate_image_bytes

    output = BytesIO()
    PILImage.new("RGB", (320, 320), "white").save(output, format="JPEG")
    result = validate_image_bytes(output.getvalue(), source_url="https://m.media-amazon.com/images/I/brand-logo.jpg")
    assert result["verdict"] == "suspected_placeholder"
    assert "source_path_looks_like_logo_ad_or_placeholder" in result["reasons"]


def test_listing_draft_hides_order_number_from_public_text(db_session):
    user = User(email=f"draft-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.asin == "B000TEST03").all()
    service.create_inventory_records(db_session, batch=batch, item_ids=[item.id for item in items], include_locked=True)
    service.create_listing_drafts(db_session, batch=batch, item_ids=[item.id for item in items])
    listing = db_session.query(Listing).filter(Listing.source_type == "amazon_vine", Listing.user_id == user.id).first()
    assert listing is not None
    assert "777-8888888-9999999" not in (listing.title or "")
    assert "777-8888888-9999999" not in (listing.description or "")
    assert listing.source_metadata["order_number"] == "777-8888888-9999999"


def test_unauthorized_users_cannot_access_vine_endpoints(db_session):
    settings.amazon_vine_import_enabled = True

    public_user = User(
        email=f"public-{uuid4()}@example.com",
        full_name="Public User",
        role="public",
        is_admin=False,
    )
    db_session.add(public_user)
    db_session.commit()
    db_session.refresh(public_user)
    with pytest.raises(HTTPException) as exc_info:
        list_vine_batches(db=db_session, current_user=public_user)
    assert exc_info.value.status_code == 403


def test_authorized_user_can_upload_xlsx_and_create_inventory_and_drafts(db_session):
    settings.amazon_vine_import_enabled = True

    owner = User(
        email=f"owner2-{uuid4()}@example.com",
        full_name="Owner User",
        role="owner",
        is_admin=True,
    )
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    batch = VineImportService().create_batch_from_upload(
        db_session,
        current_user=owner,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).order_by(VineImportItem.id.asc()).all()
    assert batch.parsed_count == 4
    assert batch.cancelled_count >= 1
    assert any(item.eligibility_status == "cancelled" for item in items)

    eligible_ids = [item.id for item in items if item.eligibility_status == "eligible"]
    inventory = create_vine_inventory(
        batch_id=batch.id,
        payload=VineImportActionRequest(item_ids=eligible_ids, include_locked=True),
        db=db_session,
        current_user=owner,
    )
    assert inventory["created"] >= 1

    drafts = create_vine_drafts(
        batch_id=batch.id,
        payload=VineImportActionRequest(item_ids=eligible_ids, include_locked=True),
        db=db_session,
        current_user=owner,
    )
    assert drafts["created"] + drafts["updated"] >= 1

    refreshed = list_vine_batches(db=db_session, current_user=owner)
    refreshed_batch = next(item for item in refreshed if item.id == batch.id)
    assert refreshed_batch.parsed_count == 4

    stored_items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible").all()
    assert any(item.listing_id for item in stored_items)
    assert any(item.inventory_item_id for item in stored_items)


def test_created_vine_records_keep_source_metadata_and_needs_photos(db_session):
    user = User(email=f"smoke-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    eligible_items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible").all()
    service.create_inventory_records(db_session, batch=batch, item_ids=[item.id for item in eligible_items], include_locked=True)
    service.create_listing_drafts(db_session, batch=batch, item_ids=[item.id for item in eligible_items])

    created = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").all()
    assert created
    assert all(listing.source_metadata.get("order_number") for listing in created)
    assert any("needs_photos" in (listing.custom_labels or []) for listing in created)
    enriched = next((listing for listing in created if (listing.source_metadata or {}).get("asin") != "B000TEST02"), created[0])
    marketplace_data = enriched.marketplace_data or {}
    assert marketplace_data.get("vine_ready_for_approval") is True
    assert "ebay" in (marketplace_data.get("targets") or [])
    assert "facebook" in (marketplace_data.get("targets") or [])
    draft_previews = marketplace_data.get("draft_previews") or {}
    assert draft_previews.get("ebay", {}).get("marketplace") == "ebay"
    assert draft_previews.get("facebook", {}).get("marketplace") == "facebook"
    # An ASIN is an Amazon source identifier, not a product model.  Preserve
    # a Model only when the source facts actually provide one.
    assert (enriched.item_specifics or {}).get("Model") != (enriched.source_metadata or {}).get("asin")
    assert (enriched.shipping_profile or {}).get("estimated") is True
    assert (enriched.shipping_profile or {}).get("manual_measurement_needed") is True
    provenance = marketplace_data.get("ebay_item_specifics_provenance") or {}
    assert provenance
    # Placeholder Brand/Type values are intentionally removed by the quality
    # gate; only evidence-backed specifics may be advertised as provenance.
    assert provenance.get("Model") != (enriched.source_metadata or {}).get("asin")
    assert all(str(value or "").strip() for value in provenance.values())
    assert draft_previews.get("ebay", {}).get("item_specifics_provenance") == provenance


def test_create_listing_drafts_includes_locked_and_restricted_rows_for_review(db_session):
    user = User(email=f"vine-review-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).all()
    target_items = [item for item in items if item.eligibility_status != "cancelled"]
    assert target_items

    result = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id for item in target_items],
    )
    assert (result["created"] + result["updated"]) >= len(target_items)

    locked_item = next(item for item in target_items if item.eligibility_status.startswith("locked_until_"))
    restricted_item = next(item for item in target_items if item.restricted_review_required)
    refreshed_locked = db_session.get(VineImportItem, locked_item.id)
    refreshed_restricted = db_session.get(VineImportItem, restricted_item.id)
    assert refreshed_locked is not None and refreshed_locked.listing_id is not None
    assert refreshed_restricted is not None and refreshed_restricted.listing_id is not None


def test_create_listing_drafts_can_include_cancelled_rows_when_requested(db_session):
    user = User(email=f"vine-cancelled-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).all()
    cancelled = next(item for item in items if item.eligibility_status == "cancelled")

    result = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[cancelled.id],
        include_cancelled=True,
        fetch_media_first=False,
    )

    assert result["skipped"] == 0
    refreshed = db_session.get(VineImportItem, cancelled.id)
    assert refreshed is not None and refreshed.listing_id is not None


def test_fetch_media_with_lookup_disabled_sets_manual_only_and_drafts_mark_needs_photos(db_session):
    settings.amazon_media_lookup_enabled = False
    settings.amazon_media_page_fallback_enabled = False

    user = User(email=f"vine-manual-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    eligible_items = (
        db_session.query(VineImportItem)
        .filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible", VineImportItem.asin.is_not(None))
        .all()
    )
    assert eligible_items

    service.fetch_media(db_session, batch=batch, item_ids=[item.id for item in eligible_items])
    refreshed = db_session.query(VineImportItem).filter(VineImportItem.id == eligible_items[0].id).one()
    assert refreshed.media_status == "manual_only"

    drafts = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id for item in eligible_items],
        fetch_media_first=False,
        require_media_for_asin=True,
        allow_drafts_without_media=False,
    )
    assert drafts["created"] == 0
    assert drafts["skipped"] >= 1
    created_listings = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").all()
    assert created_listings
    assert all("needs_photos" in (listing.custom_labels or []) for listing in created_listings)


def test_amazon_media_transient_failures_use_backoff_and_explicit_retry(db_session, monkeypatch):
    settings.amazon_media_lookup_enabled = True
    settings.amazon_media_page_fallback_enabled = True
    cache = ProductMediaCache(
        asin="B0RETRY001", marketplace_region="US", fetch_status="blocked",
        fetch_error="http_503", source_provider="page_metadata",
        fetched_at=datetime.utcnow() - timedelta(minutes=30), fetch_attempt_count=1,
        next_retry_at=datetime.utcnow() + timedelta(minutes=20),
        gallery_image_urls_json=[], local_asset_ids_json=[],
    )
    db_session.add(cache)
    db_session.commit()
    provider = AmazonProductMediaProvider(db_session, owner_user_id=None)
    calls = []

    def fetch(asin, *, title_hint=None):
        calls.append(asin)
        return {"status": "blocked", "fetch_error": "http_503", "gallery_image_urls": [], "local_asset_ids": []}

    monkeypatch.setattr(provider, "_lookup_from_product_page", fetch)
    deferred = provider.lookup_by_asin("B0RETRY001")
    assert deferred["fetch_error"] == "http_503"
    assert calls == []
    provider.lookup_by_asin("B0RETRY001", force_refresh=True)
    assert calls == ["B0RETRY001"]


def test_amazon_media_permanent_metadata_miss_requires_explicit_retry(db_session, monkeypatch):
    settings.amazon_media_lookup_enabled = True
    settings.amazon_media_page_fallback_enabled = True
    db_session.add(ProductMediaCache(
        asin="B0PERMNT01", marketplace_region="US", fetch_status="blocked",
        fetch_error="product_image_metadata_not_found", source_provider="page_metadata",
        fetched_at=datetime.utcnow() - timedelta(days=3), fetch_attempt_count=3,
        gallery_image_urls_json=[], local_asset_ids_json=[],
    ))
    db_session.commit()
    provider = AmazonProductMediaProvider(db_session, owner_user_id=None)
    calls = []
    monkeypatch.setattr(provider, "_lookup_from_product_page", lambda asin, **kwargs: calls.append(asin) or {"status": "blocked"})
    provider.lookup_by_asin("B0PERMNT01")
    assert calls == []
    provider.lookup_by_asin("B0PERMNT01", force_refresh=True)
    assert calls == ["B0PERMNT01"]


def test_create_listing_drafts_attaches_cached_amazon_images_and_is_idempotent(db_session, monkeypatch, tmp_path):
    settings.amazon_media_lookup_enabled = True
    settings.amazon_media_page_fallback_enabled = True
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    _write_cached_media_file(tmp_path, "amazon-vine/primary.jpg")
    _write_cached_media_file(tmp_path, "amazon-vine/alt.jpg")

    user = User(email=f"vine-cached-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    eligible_items = (
        db_session.query(VineImportItem)
        .filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible", VineImportItem.asin.is_not(None))
        .all()
    )
    assert eligible_items

    asin = eligible_items[0].asin
    assert asin
    db_session.add(
        ProductMediaCache(
            asin=asin,
            marketplace_region=settings.amazon_marketplace_region.upper(),
            fetch_status="fetched",
            primary_image_url="/media/amazon-vine/primary.jpg",
            gallery_image_urls_json=["/media/amazon-vine/primary.jpg", "/media/amazon-vine/alt.jpg"],
            local_asset_ids_json=[1, 2],
        )
    )
    db_session.commit()

    first = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id for item in eligible_items],
        fetch_media_first=False,
        require_media_for_asin=True,
        allow_drafts_without_media=False,
    )
    assert first["created"] >= 1
    created_listings = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").all()
    assert created_listings
    for created_listing in created_listings:
        source_row = db_session.query(VineImportItem).filter(VineImportItem.listing_id == created_listing.id).first()
        assert source_row is not None
        assert created_listing.purchase_cost is None  # ETV is not acquisition cost.
        assert created_listing.source_metadata["estimated_tax_value"] == source_row.estimated_tax_value
    assert all((listing.image_urls or []) for listing in created_listings)
    assert all("needs_photos" not in (listing.custom_labels or []) for listing in created_listings)
    assert all((listing.listing_images or []) for listing in created_listings)
    assert all(
        image.get("operator_state") == "suggested" and image.get("is_reference") is True
        for listing in created_listings
        for image in (listing.listing_images or [])
    )

    second = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id for item in eligible_items],
        fetch_media_first=False,
        require_media_for_asin=True,
        allow_drafts_without_media=False,
    )
    assert second["created"] == 0


def test_create_listing_drafts_uses_amazon_discovery_for_images_and_description(monkeypatch, db_session):
    user = User(email=f"vine-no-fallback-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    eligible_item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible").first()
    assert eligible_item is not None
    service.create_inventory_records(db_session, batch=batch, item_ids=[eligible_item.id], include_locked=True)

    def _fake_discover_for_vine_item(*args, **kwargs):  # noqa: ARG001
        return {
            "status": "matched",
            "confidence": "high",
            "asin": eligible_item.asin,
            "title": "Desk Lamp",
            "source_page_url": f"https://www.amazon.com/dp/{eligible_item.asin}",
            "images": ["/media/amazon-vine/good.jpg"],
            "local_asset_ids": [],
            "image_status": "fetched",
            "description": "Amazon page description with useful product details.",
        }

    monkeypatch.setattr("app.services.amazon_product_discovery.AmazonProductDiscoveryService.discover_for_vine_item", _fake_discover_for_vine_item)

    result = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[eligible_item.id],
        fetch_media_first=False,
        allow_drafts_without_media=True,
    )
    assert result["created"] + result["updated"] == 1
    listing = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine", Listing.id == eligible_item.listing_id).one()
    assert listing.image_urls == ["/media/amazon-vine/good.jpg"]
    assert listing.listing_images
    assert listing.listing_images[0]["operator_state"] == "suggested"
    assert listing.listing_images[0]["is_reference"] is True
    assert "vine" not in (listing.description or "").lower()
    assert listing.condition == "New"


def test_vine_draft_uses_amazon_facts_for_category_price_shipping_and_rewritten_copy(monkeypatch, db_session):
    user = User(email=f"vine-facts-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    service = VineImportService()
    batch = VineImportBatch(user_id=user.id, filename="vine.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.flush()
    item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B0POOL0001",
        product_name="Portable Pool Pump with Filter",
        category="Collectibles > Cameras",
        estimated_tax_value=0,
        eligibility_status="eligible",
    )
    db_session.add(item)
    db_session.commit()

    monkeypatch.setattr(
        AmazonProductDiscoveryService,
        "discover_for_vine_item",
        lambda *args, **kwargs: {
            "status": "matched", "confidence": "high", "asin": "B0POOL0001",
            "source_page_url": "https://www.amazon.com/dp/B0POOL0001",
            "images": ["/media/amazon-vine/pool-pump.jpg"], "local_asset_ids": [], "image_status": "fetched",
            "description": "Original Amazon copy that should not be pasted word for word.",
            "product_facts": {
                "title": "AquaFlow Portable Pool Pump with Filter",
                "current_price": 8.99, "price_source": "asin_product_offer_widget_v2",
                "feature_bullets": ["Compact filter pump for above-ground pools"],
                "specifications": {"Power Source": "Corded electric"},
                "breadcrumbs": ["Patio, Lawn & Garden", "Pools & Spas", "Pool Pumps"],
            },
        },
    )

    result = service.create_listing_drafts(db_session, batch=batch, item_ids=[item.id], allow_drafts_without_media=True)
    assert result["created"] == 1
    listing = db_session.get(Listing, item.listing_id)
    assert listing is not None
    assert listing.category_suggestion.endswith("Pool Pumps")
    assert listing.listing_price == 8.99
    assert listing.suggested_price == 8.99
    assert listing.marketplace_data["pricing_analysis"]["reference_market_price"] == 8.99
    assert listing.marketplace_data["pricing_analysis"]["needs_price_research"] is False
    assert listing.marketplace_data["shipping"]["buyer_pays_shipping"] is True
    assert listing.marketplace_data["shipping"]["pricing_rule"] == "buyer_pays_under_25"
    assert "Original Amazon copy" not in (listing.description or "")
    assert listing.source_metadata["amazon_product_facts"]["current_price"] == 8.99


def test_vine_initial_draft_resolves_category_id_from_local_tree(monkeypatch, db_session):
    from sqlalchemy import text

    db_session.execute(text("""create table if not exists ebay_taxonomy_categories (
        marketplace text, category_tree_id text, category_tree_version text,
        category_id text, category_name text, parent_category_id text,
        leaf boolean, full_path text, depth integer
    )"""))
    db_session.execute(text("""insert into ebay_taxonomy_categories (marketplace, category_tree_id, category_tree_version, category_id, category_name, parent_category_id, leaf, full_path, depth) values
        ('EBAY_US','0','134','301001','Desk Lamps',null,true,'Root > Home & Garden > Lamps, Lighting & Ceiling Fans > Desk Lamps',4),
        ('EBAY_US','0','134','301002','Floor Lamps',null,true,'Root > Home & Garden > Lamps, Lighting & Ceiling Fans > Floor Lamps',4),
        ('EBAY_US','0','134','301003','Other Home Décor',null,true,'Root > Home & Garden > Home Décor > Other Home Décor',4)"""))
    user = User(email=f"vine-initial-category-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="vine.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B0LAMP0001", product_name="Adjustable Desk Lamp with Metal Shade", category="Home", eligibility_status="eligible")
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda *args, **kwargs: {
        "status": "matched", "asin": item.asin, "images": [], "local_asset_ids": [], "image_status": "pending",
        "description": "", "product_facts": {"title": item.product_name, "product_type": "Desk Lamp"},
    })

    result = VineImportService().create_listing_drafts(db_session, batch=batch, item_ids=[item.id], allow_drafts_without_media=True)

    listing = db_session.get(Listing, item.listing_id)
    assert result["created"] == 1
    assert listing.category_id == "301001"
    assert listing.category_suggestion == "Desk Lamps"
    assert listing.source_metadata["category_validation"]["status"] == "valid_local"
    assert listing.source_metadata["category_validation"]["full_path"].endswith("Desk Lamps")


def test_vine_specific_category_rules_use_product_identity_not_incidental_bullets():
    item = VineImportItem(product_name="Portable Pool Booster Pump with Filter")
    category, source = VineImportService()._resolve_category(item, amazon_facts={
        "title": item.product_name,
        "feature_bullets": ["Includes camera-style app monitoring and pet-safe materials"],
        "breadcrumbs": ["Electronics", "Camera Accessories"],
    })
    assert category.endswith("Pool Pumps")
    assert source == "keyword_rules"


def test_vine_draft_uses_seller_paid_shipping_at_ten_or_more(monkeypatch, db_session):
    user = User(email=f"vine-shipping-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    service = VineImportService()
    batch = VineImportBatch(user_id=user.id, filename="vine.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B0PRICE001", product_name="Desk Lamp", estimated_tax_value=0, eligibility_status="eligible")
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda *args, **kwargs: {
        "status": "matched", "asin": item.asin, "images": [], "local_asset_ids": [], "image_status": "pending",
        "description": "", "product_facts": {"current_price": 10.00, "price_source": "asin_product_offer_widget_v2", "title": "Desk Lamp"},
    })
    service.create_listing_drafts(db_session, batch=batch, item_ids=[item.id], allow_drafts_without_media=True)
    listing = db_session.get(Listing, item.listing_id)
    assert listing is not None
    assert listing.listing_price == 10.00
    assert listing.marketplace_data["pricing_analysis"]["reference_market_price"] == 10.00
    assert listing.marketplace_data["shipping"]["buyer_pays_shipping"] is True
    assert listing.marketplace_data["shipping"]["pricing_rule"] == "buyer_pays_under_25"


def test_vine_shipping_price_rule_keeps_both_verified_ebay_tiers():
    from app.services.vine_import_service import _apply_vine_shipping_price_rule

    under = {"shipping": {"package_weight": None, "package_dimensions": {}}}
    _apply_vine_shipping_price_rule(under, 24.99)
    assert under["shipping"]["buyer_pays_shipping"] is True
    assert under["shipping"]["free_shipping"] is False
    assert under["shipping"]["pricing_rule"] == "buyer_pays_under_25"

    threshold = {"shipping": {"package_weight": None, "package_dimensions": {}}}
    _apply_vine_shipping_price_rule(threshold, 25.00)
    assert threshold["shipping"]["buyer_pays_shipping"] is False
    assert threshold["shipping"]["free_shipping"] is True
    assert threshold["shipping"]["pricing_rule"] == "free_shipping_at_or_above_25"
    assert threshold["shipping"]["package_weight"] is None


def test_vine_category_and_pricing_policy_uses_amazon_offer_when_available():
    service = VineImportService()
    pool_pump = VineImportItem(
        product_name="Pool Booster Pump Compatible With Pools",
        category="Collectibles > Cameras",
        estimated_tax_value=0,
        asin="B0POOLPRICE",
        amazon_match_asin="B0POOLPRICE",
        amazon_match_status="matched",
    )
    category, source = service._resolve_category(pool_pump, amazon_facts={"current_price": 287.0})
    pricing = service._pricing_from_amazon(pool_pump, amazon_facts={"current_price": 8.99, "price_source": "asin_product_offer_widget_v2"})
    assert category.endswith("Pool Pumps")
    assert source == "keyword_rules"
    assert pricing["listing_price"] == 8.99
    assert pricing["reference_market_price"] == 8.99
    assert pricing["price_source"] == "Amazon current offer"


def test_positive_vine_etv_is_default_when_amazon_offer_is_unavailable():
    item = VineImportItem(product_name="Unmatched product", estimated_tax_value=24.99)
    pricing = VineImportService()._pricing_from_amazon(item, amazon_facts={})
    assert pricing["listing_price"] == 24.99
    assert pricing["quick_sale_price"] is None
    assert pricing["vine_etv_reference"] == 24.99
    assert pricing["provenance"] == "vine_etv_fallback"
    assert pricing["needs_price_research"] is False


def test_vine_category_resolver_rejects_amazon_policy_breadcrumbs():
    service = VineImportService()
    toilet = VineImportItem(product_name="Portable Toilet for Adults 6.6 Gal Camping RV Toilet", category="Amazon > FG 1910 > FREE 30-day refund/replacement")
    category, source = service._resolve_category(toilet, amazon_facts={"title": toilet.product_name, "breadcrumbs": ["Amazon", "FG 1910", "FREE 30-day refund/replacement"]})
    assert category.endswith("Portable Toilets")
    assert source == "keyword_rules"


def test_vine_category_resolver_maps_boxing_protection_without_source_noise():
    service = VineImportService()
    item = VineImportItem(product_name="Boxing Groin Protector Cup Protective Gear", category="Read the full returns policy > Report an issue with this product")
    category, source = service._resolve_category(item, amazon_facts={"title": item.product_name})
    assert "Boxing & MMA" in category
    assert "refund" not in category.lower()
    assert source == "keyword_rules"


def test_vine_category_resolver_never_treats_numeric_export_value_as_category_path():
    item = VineImportItem(
        product_name="YUEHISY Handheld Inkjet Printer for QR Code and Barcode Marking",
        category="2208",
    )
    category, source = VineImportService()._resolve_category(item, amazon_facts={"title": item.product_name})
    assert category != "2208"
    assert source != "vine_export"


def test_vine_title_limit_clips_on_word_boundary():
    title = VineImportService()._generate_title("Brand Portable Product With A Very Long Descriptive Name That Must Stay Searchable And Readable For Buyers")
    assert len(title) <= 80
    assert not title.endswith(("-", ",", ":"))
    assert title.split()[-1] != "Descriptiv"


def test_vine_title_sanitizes_source_promotional_fragments():
    title = VineImportService()._generate_title("Portable Toilet - Free Shipping - 30-day refund")
    lowered = title.lower()
    assert "free shipping" not in lowered
    assert "refund" not in lowered


@pytest.mark.parametrize(
    ("product_name", "expected_category"),
    [
        ('Solid Wood Asymmetrical Irregular Framed Wall Mirror, 24"x36"', "Home & Garden > Home Décor > Mirrors"),
        ("36V Lithium Battery Charger 900W 20A", "Consumer Electronics > Multipurpose Batteries & Power > Battery Chargers"),
    ],
)
def test_vine_semantic_category_rules_cover_mirrors_and_battery_chargers(product_name, expected_category):
    item = VineImportItem(product_name=product_name, category="Computers/Tablets & Networking")
    category, source = VineImportService()._resolve_category(item, amazon_facts={"title": product_name})
    assert category == expected_category
    assert source == "keyword_rules"


def test_verified_category_id_accepts_only_known_toy_aliases_and_rejects_generic_automotive():
    assert verified_category_id("toys") == "234"
    assert verified_category_id("games & puzzles") == "234"
    assert verified_category_id("games") == "234"
    # 11808 is a Sealers & Sealing Machines leaf, not an Automotive fallback.
    assert verified_category_id("automotive") is None
    assert verified_category_id("unknown category") is None


def test_verified_category_id_maps_selfie_sticks_to_cached_leaf():
    assert verified_category_id("Cell Phones & Accessories > Cell Phone Accessories > Selfie Sticks") == "30093"


def test_verified_category_id_maps_tablet_keyboard_cases_to_local_leaf():
    assert verified_category_id("Consumer Electronics > Computers & Accessories > Tablet Accessories > Keyboard Cases") == "176973"
    assert verified_category_id("Computers/Tablets & Networking > Tablet & eBook Reader Accs > Cases, Covers, Keyboard Folios") == "176973"


def test_shared_shipping_policy_charges_buyer_below_twenty_five_dollars():
    low = derive_shipping_profile(listing={"listing_price": 24.99})
    regular = derive_shipping_profile(listing={"listing_price": 25.00})
    assert low["buyer_pays_shipping"] is True
    assert low["free_shipping"] is False
    assert regular["buyer_pays_shipping"] is False
    assert regular["free_shipping"] is True
    assert regular["shipping_charge_mode"] == "included"


def test_vine_pricing_prefers_current_amazon_price_over_etv():
    item = VineImportItem(product_name="Example", estimated_tax_value=46.82, asin="B000000000", amazon_match_asin="B000000000", amazon_match_status="matched")
    pricing = VineImportService()._pricing_from_amazon(item, amazon_facts={"current_price": 41.0, "price_source": "asin_product_offer_widget_v2"})
    assert pricing["listing_price"] == 41.0
    assert pricing["reference_market_price"] == 41.0
    assert pricing["vine_etv_reference"] == 46.82
    assert pricing["price_source"] == "Amazon current offer"


def test_vine_rejects_zero_etv_and_mismatched_amazon_offer():
    service = VineImportService()
    item = VineImportItem(product_name="Example", estimated_tax_value=0, asin="B000000001", amazon_match_asin="B000000002", amazon_match_status="mismatch")
    pricing = service._pricing_from_amazon(item, amazon_facts={"current_price": 41, "price_source": "asin_product_offer_widget_v2"})
    assert pricing["listing_price"] is None
    assert pricing["needs_price_research"] is True


def test_vine_uses_positive_etv_after_mismatched_or_missing_amazon_offer():
    service = VineImportService()
    item = VineImportItem(product_name="Example", estimated_tax_value=17.25, asin="B000000001", amazon_match_asin="B000000002", amazon_match_status="mismatch")
    pricing = service._pricing_from_amazon(item, amazon_facts={"current_price": 41, "price_source": "asin_product_offer_widget_v2"})
    assert pricing["listing_price"] == 17.25
    assert pricing["provenance"] == "vine_etv_fallback"


def test_vine_normalized_facts_detects_substantive_evidence():
    from app.services.vine_import_service import _facts_have_content
    assert _facts_have_content({"current_price": 41.0})
    assert not _facts_have_content({"title": "", "feature_bullets": [], "specifications": {}})


def test_repair_vine_listing_images_replaces_unsafe_sources_with_amazon_cache(db_session, monkeypatch, tmp_path):
    user = User(email=f"vine-repair-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    # This test verifies the already cached, downloaded image path. Keep it
    # independent of live Amazon page availability and prevent a network
    # fallback from replacing the expected cache result during the full suite.
    monkeypatch.setattr(settings, "amazon_media_lookup_enabled", False)
    monkeypatch.setattr(settings, "amazon_media_page_fallback_enabled", False)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    eligible_item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible").first()
    assert eligible_item is not None
    service.create_inventory_records(db_session, batch=batch, item_ids=[eligible_item.id], include_locked=True)
    service.create_listing_drafts(db_session, batch=batch, item_ids=[eligible_item.id], allow_drafts_without_media=True)

    listing = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine", Listing.id == eligible_item.listing_id).one()
    listing.listing_images = normalize_listing_images(
        listing_images=[
            {
                "storage_path": "/media/vine-search-auto/bad.jpg",
                "source_url": "https://example.invalid/bad.jpg",
                "source_platform": "amazon",
                "operator_state": "suggested",
                "is_reference": True,
            }
        ],
        approved=False,
        default_is_reference=True,
        source_platform="amazon",
    )
    listing.image_urls = ["/media/vine-search-auto/bad.jpg"]
    cache = db_session.query(ProductMediaCache).filter(ProductMediaCache.asin == eligible_item.asin).first()
    if cache is None:
        cache = ProductMediaCache(
            asin=eligible_item.asin,
            marketplace_region=settings.amazon_marketplace_region.upper(),
        )
    cache.fetch_status = "fetched"
    cache.source_provider = "page_metadata"
    cache.primary_image_url = _write_cached_media_file(tmp_path, "amazon-vine/good.jpg")
    cache.gallery_image_urls_json = [
        _write_cached_media_file(tmp_path, "amazon-vine/good.jpg"),
        _write_cached_media_file(tmp_path, "amazon-vine/second.jpg"),
    ]
    cache.local_asset_ids_json = []
    db_session.add(cache)
    db_session.commit()

    result = service.repair_vine_listing_images(
        db_session,
        user_id=user.id,
        listing_ids=[listing.id],
        include_archived=False,
        force_refresh=True,
        use_bridge_session=False,
    )
    refreshed = db_session.get(Listing, listing.id)
    assert refreshed is not None
    assert result["updated"] == 1
    assert all("vine-search" not in str(image.get("storage_path") or "") for image in (refreshed.listing_images or []))
    assert refreshed.image_urls and refreshed.image_urls[0] == "/media/amazon-vine/good.jpg"
    assert refreshed.listing_images
    assert all(image.get("operator_state") == "suggested" for image in (refreshed.listing_images or []))
    assert all(image.get("is_reference") is True for image in (refreshed.listing_images or []))
    assert "vine" not in (refreshed.description or "").lower()
    assert refreshed.condition == "New"
    assert refreshed.needs_review is True
    assert getattr(refreshed.status, "value", str(refreshed.status)).lower() == "processed"


def test_repair_vine_listing_images_is_scoped_to_requested_batch(db_session, monkeypatch):
    user = User(email=f"vine-batch-scope-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch_a = VineImportBatch(user_id=user.id, filename="first.xlsx", source_type="xlsx")
    batch_b = VineImportBatch(user_id=user.id, filename="second.xlsx", source_type="xlsx")
    listing_a = Listing(user_id=user.id, title="First batch item", source_type="amazon_vine")
    listing_b = Listing(user_id=user.id, title="Second batch item", source_type="amazon_vine")
    db_session.add_all([batch_a, batch_b, listing_a, listing_b])
    db_session.flush()
    item_a = VineImportItem(batch_id=batch_a.id, user_id=user.id, asin="B000SCOPE1", product_name="First", eligibility_status="eligible", listing_id=listing_a.id)
    item_b = VineImportItem(batch_id=batch_b.id, user_id=user.id, asin="B000SCOPE2", product_name="Second", eligibility_status="eligible", listing_id=listing_b.id)
    db_session.add_all([item_a, item_b])
    db_session.commit()

    seen = []
    def _discover(self, *, asin=None, **kwargs):  # noqa: ANN001
        seen.append(asin)
        return {}

    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", _discover)
    result = VineImportService().repair_vine_listing_images(
        db_session,
        user_id=user.id,
        batch_id=batch_a.id,
        force_refresh=True,
        use_bridge_session=False,
    )
    assert result["processed"] == 1
    assert seen == ["B000SCOPE1"]


def test_repair_vine_listing_images_since_order_date_targets_recent_rows(db_session, monkeypatch):
    user = User(email=f"vine-recent-scope-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="recent.xlsx", source_type="xlsx")
    recent_listing = Listing(user_id=user.id, title="Recent batch item", source_type="amazon_vine")
    older_listing = Listing(user_id=user.id, title="Older batch item", source_type="amazon_vine")
    db_session.add_all([batch, recent_listing, older_listing])
    db_session.flush()
    recent_item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000RECENT1",
        product_name="Recent Item",
        order_date=date(2026, 6, 15),
        eligibility_status="eligible",
        listing_id=recent_listing.id,
    )
    older_item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000OLDER1",
        product_name="Older Item",
        order_date=date(2026, 6, 14),
        eligibility_status="eligible",
        listing_id=older_listing.id,
    )
    db_session.add_all([recent_item, older_item])
    db_session.commit()

    seen: list[str | None] = []

    def _discover(self, *, asin=None, **kwargs):  # noqa: ANN001
        seen.append(asin)
        return {}

    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", _discover)
    result = VineImportService().repair_vine_listing_images(
        db_session,
        user_id=user.id,
        since_order_date=date(2026, 6, 15),
        force_refresh=True,
        use_bridge_session=False,
    )
    assert result["processed"] == 1
    assert seen == ["B000RECENT1"]


def test_auto_build_batch_drafts_force_refreshes_recent_vine_images(db_session, monkeypatch):
    user = User(email=f"vine-autobuild-recent-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="auto-build.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.flush()
    recent_item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000RECENT2",
        product_name="Recent Item",
        order_date=date(2026, 6, 15),
        eligibility_status="eligible",
    )
    older_item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000OLDER2",
        product_name="Older Item",
        order_date=date(2026, 6, 14),
        eligibility_status="eligible",
    )
    db_session.add_all([recent_item, older_item])
    db_session.commit()

    calls: list[dict[str, object]] = []

    def _fake_create_listing_drafts(self, db, *, batch, item_ids, include_cancelled, fetch_media_first, require_media_for_asin, allow_drafts_without_media):  # noqa: ANN001
        assert fetch_media_first is True
        for item_id in item_ids:
            item = db.get(VineImportItem, item_id)
            if item is not None:
                item.listing_id = item_id + 1000
                db.add(item)
        db.commit()
        return {"created": len(item_ids), "updated": 0, "skipped": 0, "created_listing_ids": [item_id + 1000 for item_id in item_ids]}

    def _fake_repair(self, db, **kwargs):  # noqa: ANN001
        calls.append({
            "listing_ids": kwargs.get("listing_ids"),
            "force_refresh": kwargs.get("force_refresh"),
            "only_missing_images": kwargs.get("only_missing_images"),
            "since_order_date": kwargs.get("since_order_date"),
        })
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
            "listing_ids": kwargs.get("listing_ids") or [],
            "batch_id": kwargs.get("batch_id"),
        }

    monkeypatch.setattr(VineImportService, "create_listing_drafts", _fake_create_listing_drafts)
    monkeypatch.setattr(VineImportService, "repair_vine_listing_images", _fake_repair)

    result = VineImportService().auto_build_batch_drafts(db_session, batch=batch, new_only=True, include_cancelled=True)
    assert result["draft_result"]["created"] == 2
    assert len(calls) == 3
    assert calls[0]["force_refresh"] is True
    assert calls[0]["only_missing_images"] is False
    assert calls[0]["since_order_date"] == date(2026, 6, 15)
    assert calls[0]["listing_ids"] == [1001]
    assert calls[1]["force_refresh"] is False
    assert calls[1]["only_missing_images"] is True
    assert calls[1]["since_order_date"] is None
    assert calls[1]["listing_ids"] == [1002]
    assert calls[2]["force_refresh"] is True
    assert calls[2]["only_missing_images"] is True
    assert calls[2]["listing_ids"] == [1001, 1002]


def test_create_listing_drafts_fetch_media_first_uses_bridge_fallback_when_images_missing(db_session, monkeypatch, tmp_path):
    user = User(email=f"vine-fetch-media-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    batch = VineImportBatch(user_id=user.id, filename="fetch-media.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.flush()
    item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000FETCH1",
        product_name="Fetch Media Item",
        eligibility_status="eligible",
    )
    db_session.add(item)
    db_session.commit()

    bridged: dict[str, object] = {}

    def _discover(self, *, asin=None, product_name=None, manual_url=None):  # noqa: ANN001
        return {"asin": asin or "B000FETCH1", "status": "ok", "images": [], "product_facts": {}}

    def _bridge_capture(self, db, asin, title_hint, **kwargs):  # noqa: ANN001
        primary = _write_cached_media_file(tmp_path, f"amazon-vine/{asin.lower()}-primary.jpg")
        secondary = _write_cached_media_file(tmp_path, f"amazon-vine/{asin.lower()}-secondary.jpg")
        cache = ProductMediaCache(
            asin=asin,
            marketplace_region=settings.amazon_marketplace_region.upper(),
            fetch_status="fetched",
            source_provider="bridge_browser",
            primary_image_url=primary,
            gallery_image_urls_json=[primary, secondary],
        )
        db.add(cache)
        db.flush()
        bridged["asin"] = asin
        bridged["title_hint"] = title_hint
        return cache

    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", _discover)
    monkeypatch.setattr(VineImportService, "_bridge_capture_for_asin", _bridge_capture)

    result = VineImportService().create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id],
        fetch_media_first=True,
        allow_drafts_without_media=True,
    )
    db_session.refresh(item)
    listing = db_session.get(Listing, item.listing_id)
    assert result["created"] == 1
    assert bridged["asin"] == "B000FETCH1"
    assert listing is not None
    assert listing.image_urls == ["/media/amazon-vine/b000fetch1-primary.jpg", "/media/amazon-vine/b000fetch1-secondary.jpg"]
    assert listing.listing_images
    assert all(image.get("operator_state") == "suggested" for image in listing.listing_images)


def test_vine_draft_without_usable_media_always_gets_durable_recovery_job(db_session, monkeypatch):
    user = User(email=f"vine-durable-dispatch-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="no-gallery.csv", source_type="csv")
    db_session.add(batch)
    db_session.flush()
    item = VineImportItem(
        batch_id=batch.id, user_id=user.id, asin="B00JOB0001",
        product_name="Sealed Catalog Product Model J1", eligibility_status="eligible",
    )
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda *args, **kwargs: {
        "status": "manual_review_needed", "asin": item.asin, "images": [], "product_facts": {},
    })

    result = VineImportService().create_listing_drafts(
        db_session, batch=batch, item_ids=[item.id], fetch_media_first=False,
        allow_drafts_without_media=True,
    )
    job = db_session.query(VineImageRecoveryJob).filter_by(user_id=user.id, asin=item.asin).one()
    listing = db_session.get(Listing, item.listing_id)
    assert result["created"] == 1
    assert job.listing_id == listing.id
    assert job.title_hint == listing.title
    assert job.status == "pending"
    assert listing.image_urls == []


def test_repair_all_vine_listing_images_chunks_the_full_catalog(db_session, monkeypatch):
    user = User(email=f"vine-repair-all-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listings = [
        Listing(user_id=user.id, source_type="amazon_vine", title=f"Vine item {index}", custom_labels=["amazon_vine"])
        for index in range(3)
    ]
    db_session.add_all(listings)
    db_session.commit()

    calls: list[list[int]] = []

    def _fake_repair(self, db, **kwargs):  # noqa: ANN001
        calls.append(list(kwargs.get("listing_ids") or []))
        return {
            "updated": len(kwargs.get("listing_ids") or []),
            "removed_unsafe": 0,
            "already_present": 0,
            "missing_asin": 0,
            "no_cache": 0,
            "bridge_refetched": 0,
            "bridge_failed": 0,
            "total_vine_listings": len(kwargs.get("listing_ids") or []),
            "processed": len(kwargs.get("listing_ids") or []),
            "listing_ids": kwargs.get("listing_ids") or [],
        }

    monkeypatch.setattr(VineImportService, "repair_vine_listing_images", _fake_repair)
    result = VineImportService().repair_all_vine_listing_images(
        db_session,
        user_id=user.id,
        include_archived=False,
        force_refresh=True,
        use_bridge_session=True,
        only_missing_images=True,
        chunk_size=2,
    )
    assert result["total_vine_listings"] == 3
    assert result["updated"] == 3
    assert calls == [[listings[0].id, listings[1].id], [listings[2].id]]


def test_refresh_batch_drafts_from_stored_amazon_facts_sets_new_condition_and_policy_preferences(db_session):
    user = User(email=f"vine-refresh-metadata-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="refresh.xlsx", source_type="xlsx")
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        title="Old title",
        description="Old description",
        category_suggestion="Collectibles > Cameras",
        condition="Used",
        source_metadata={
            "amazon_product_facts": {
                "title": "Pool Booster Pump",
                "feature_bullets": ["Powerful pump"],
                "specifications": {"Power Source": "Corded electric"},
                "breadcrumbs": ["Home & Garden", "Yard, Garden & Outdoor Living", "Pools & Spas", "Pool Pumps"],
            }
        },
        marketplace_data={},
        condition_data={"condition_bucket": "used", "operator_review_required": False},
        listing_images=[{"storage_path": "/media/pool-pump.jpg", "operator_state": "approved", "role": "primary"}],
        listing_price=24.99,
        shipping_profile={"manual_measurement_needed": False},
    )
    db_session.add_all([batch, listing])
    db_session.flush()
    item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000REFRESH",
        product_name="Pool Booster Pump",
        order_date=date(2026, 6, 15),
        eligibility_status="eligible",
        listing_id=listing.id,
    )
    db_session.add(item)
    db_session.commit()

    result = VineImportService().refresh_batch_drafts_from_stored_amazon_facts(db_session, batch=batch)
    refreshed = db_session.get(Listing, listing.id)
    assert result["updated"] == 1
    assert refreshed is not None
    assert refreshed.condition == "New"
    assert "Pool Pumps" in (refreshed.category_suggestion or "")
    assert refreshed.marketplace_data["policy_preferences"]["returns_accepted"] is False
    assert refreshed.marketplace_data["policy_preferences"]["return_policy_preference"] == "no_returns_accepted"
    # A deterministic fallback is not a finished Vine rewrite. Provider work
    # remains scheduled until the original facts have been rewritten into
    # buyer-facing copy by the configured AI provider.
    assert refreshed.needs_review is False
    # No verified account policy is available in this fixture; explicit
    # shipping setup is an operator action and must remain out of Needs Review.
    assert refreshed.processing_state == "needs_attention"
    assert "shipping policy setup required" in refreshed.processing_blocking_reason.lower()
    assert getattr(refreshed.status, "value", str(refreshed.status)).lower() == "processed"


def test_refresh_batch_preserves_operator_locked_specifics_and_provenance(db_session):
    user = User(email=f"vine-refresh-locked-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="locked.xlsx", source_type="xlsx")
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        title="Single item, operator corrected",
        description="Operator-authored description stays unchanged.",
        item_specifics={"Number of Items": "1", "Pack Quantity": "1"},
        source_metadata={
            "amazon_product_facts": {
                "title": "Example accessory 2 pack",
                "feature_bullets": ["Two pieces included"],
                "specifications": {"Number of Items": "2", "Pack Quantity": "2"},
            },
            "recovery": {
                "field_provenance": {"item_specifics": "human_operator", "description": "human_operator"},
                "operator_locked_fields": ["item_specifics", "description"],
            },
        },
        marketplace_data={},
        condition="New",
        listing_price=19.99,
    )
    db_session.add_all([batch, listing])
    db_session.flush()
    db_session.add(VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000LOCKED1",
        product_name="Example accessory 2 pack",
        order_date=date(2026, 9, 1),
        eligibility_status="eligible",
        listing_id=listing.id,
    ))
    db_session.commit()

    VineImportService().refresh_batch_drafts_from_stored_amazon_facts(db_session, batch=batch)
    refreshed = db_session.get(Listing, listing.id)
    assert refreshed.item_specifics == {"Number of Items": "1", "Pack Quantity": "1"}
    assert refreshed.description == "Operator-authored description stays unchanged."
    assert refreshed.source_metadata["recovery"]["operator_locked_fields"] == ["item_specifics", "description"]
    assert refreshed.source_metadata["recovery"]["field_provenance"]["item_specifics"] == "human_operator"


def test_refresh_batch_preserves_codex_recovered_description(db_session):
    user = User(email=f"vine-refresh-codex-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="codex.xlsx", source_type="xlsx")
    codex_description = (
        "This compact USB hub adds extra connectivity for compatible Surface Pro devices. "
        "It provides multiple USB ports for peripherals and accessories while keeping a tidy desk setup. "
        "Check the connector and device compatibility before purchase."
    )
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        title="USB hub for Surface Pro",
        description=codex_description,
        canonical_description=codex_description,
        item_specifics={"Capacity": "802.3a"},
        source_metadata={
            "amazon_product_facts": {
                "title": "USB Hub for Surface Pro",
                "brand": "Acme",
                "feature_bullets": ["Multiple USB ports for compatible devices"],
                "specifications": {"Capacity": "802.3a"},
            },
            "recovery": {"field_provenance": {"description": "codex_revenue_recovery"}},
        },
        marketplace_data={},
        condition="New",
        listing_price=24.99,
    )
    db_session.add_all([batch, listing]); db_session.flush()
    db_session.add(VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000CODEX01",
        product_name="USB Hub for Surface Pro",
        order_date=date(2026, 9, 1),
        eligibility_status="eligible",
        listing_id=listing.id,
    ))
    db_session.commit()

    VineImportService().refresh_batch_drafts_from_stored_amazon_facts(db_session, batch=batch)
    refreshed = db_session.get(Listing, listing.id)
    assert refreshed.description == codex_description
    assert refreshed.canonical_description == codex_description


def test_discover_for_vine_item_allows_title_search(db_session, monkeypatch):
    provider = AmazonProductMediaProvider(db_session, owner_user_id=None)
    service = AmazonProductDiscoveryService(provider)

    html = """
    <html>
      <body>
        <div data-asin="B000BAD000">
          <span class="a-size-medium a-color-base a-text-normal">Completely Different Item</span>
        </div>
        <div data-asin="B000GOOD01">
          <span class="a-size-medium a-color-base a-text-normal">Desk Lamp LED Table Light</span>
        </div>
      </body>
    </html>
    """

    class FakeResponse:
        status_code = 200
        text = html

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def get(self, url):
            return FakeResponse()

    lookup_calls = {"asin": None}

    def _fake_lookup_by_asin(self, asin, **kwargs):  # noqa: ARG001
        lookup_calls["asin"] = asin
        return {
            "status": "fetched",
            "primary_image_url": "/media/amazon-vine/good.jpg",
            "gallery_image_urls": ["/media/amazon-vine/good.jpg"],
            "local_asset_ids": [1],
            "description": None,
        }

    monkeypatch.setattr("app.services.amazon_product_discovery.httpx.Client", FakeClient)
    monkeypatch.setattr("app.services.amazon_media.AmazonProductMediaProvider.lookup_by_asin", _fake_lookup_by_asin)
    monkeypatch.setattr("app.services.amazon_media.AmazonProductMediaProvider.fetch_product_page_description", lambda self, asin, title_hint=None: "Title search description")

    result = service.discover_for_vine_item(asin="B000GOOD02", product_name="Desk Lamp", manual_url=None)
    assert result["asin"] == "B000GOOD01"
    assert result["requested_asin"] == "B000GOOD02"
    assert result["asin_cross_check"] == "not_matched_title_identity_used"
    assert result["identity_method"] == "product_title_search"
    assert lookup_calls["asin"] == "B000GOOD01"
    assert result["description"] == "Title search description"
    assert result["images"] == ["/media/amazon-vine/good.jpg"]


def test_discover_for_vine_item_never_substitutes_a_different_asin_when_images_are_missing(monkeypatch, db_session):
    provider = AmazonProductMediaProvider(db_session, owner_user_id=None)
    service = AmazonProductDiscoveryService(provider)

    monkeypatch.setattr(
        "app.services.amazon_media.AmazonProductMediaProvider.lookup_by_asin",
        lambda self, asin, **kwargs: {
            "status": "blocked",
            "primary_image_url": None,
            "gallery_image_urls": [],
            "local_asset_ids": [],
            "fetch_error": "http_404",
        },
    )
    title_search_calls = []
    monkeypatch.setattr(service, "_discover_from_title", lambda *args, **kwargs: title_search_calls.append(args) or {"status": "matched", "asin": "B000GOOD02"})

    result = service.discover_for_item(asin="B000ASIN01", product_name="Desk Lamp", manual_url=None, allow_title_search=True)
    assert result["asin"] == "B000ASIN01"
    assert result["status"] == "manual_review_needed"
    assert result["images"] == []
    assert title_search_calls == []


def test_create_listing_drafts_resolves_title_only_rows_via_search(monkeypatch, db_session):
    user = User(email=f"vine-title-only-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible").first()
    assert item is not None
    item.asin = None
    db_session.add(item)
    db_session.commit()

    def _fake_discover_for_vine_item(*args, **kwargs):  # noqa: ARG001
        return {
            "status": "matched",
            "confidence": "high",
            "asin": "B000TITLE1",
            "title": "Desk Lamp",
            "source_page_url": "https://www.amazon.com/dp/B000TITLE1",
            "images": ["/media/amazon-vine/title-match.jpg"],
            "local_asset_ids": [],
            "image_status": "fetched",
            "description": "Amazon page description with useful product details.",
        }

    monkeypatch.setattr("app.services.amazon_product_discovery.AmazonProductDiscoveryService.discover_for_vine_item", _fake_discover_for_vine_item)

    result = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id],
        fetch_media_first=False,
        allow_drafts_without_media=True,
    )
    assert result["created"] == 1
    refreshed_item = db_session.get(VineImportItem, item.id)
    assert refreshed_item is not None
    assert refreshed_item.asin == "B000TITLE1"
    listing = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").first()
    assert listing is not None
    assert listing.image_urls == ["/media/amazon-vine/title-match.jpg"]
    assert "vine" not in (listing.description or "").lower()
    assert listing.condition == "New"


def test_is_unsafe_vine_image_flags_vine_search_last():
    assert _is_unsafe_vine_image({"storage_path": "storage/vine-search-last/example.jpg"})


def test_fetch_media_handles_missing_asin_gracefully(db_session):
    user = User(email=f"vine-missing-asin-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        order_number="111-2222222-3333333",
        asin=None,
        product_name="No ASIN Item",
        order_type="ORDER",
        eligibility_status="eligible",
        media_status="pending",
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)

    result = service.fetch_media(db_session, batch=batch, item_ids=[item.id])
    assert result["blocked"] == 0
    refreshed = db_session.query(VineImportItem).filter(VineImportItem.id == item.id).one()
    assert refreshed.media_status in {"search_failed", "no_search_match", "missing_identifiers", "search_http_error"}


def test_vine_duplicate_import_reuses_existing_listing(db_session):
    service = VineImportService()
    user = User(email=f"vine-dedupe-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    batch_a = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=build_sample_csv(),
        reference_date=date(2026, 5, 5),
    )
    item_a = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_a.id).first()
    first_result = service.create_listing_drafts(db_session, batch=batch_a, item_ids=[item_a.id], fetch_media_first=False)
    assert first_result["created"] == 1

    batch_b = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=build_sample_csv(),
        reference_date=date(2026, 5, 5),
    )
    item_b = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_b.id).first()
    second_result = service.create_listing_drafts(db_session, batch=batch_b, item_ids=[item_b.id], fetch_media_first=False)
    assert second_result["created"] == 0
    db_session.refresh(item_b)
    assert item_b.listing_id is not None
    created = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").all()
    assert len(created) == 1


def test_real_batch_import_reuses_product_when_csv_row_moves(db_session, monkeypatch):
    service = VineImportService()
    user = User(email=f"vine-row-move-import-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.commit(); db_session.refresh(user)
    header = "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
    same = "Portable Work Light,B0ROWIMPORT1,01/01/2025,ROW-ORDER-1,Acme,Lighting,ordered,07/01/2025,https://www.amazon.com/dp/B0ROWIMPORT1,19.99\n"
    # Empty CSV records move the exact same source content from physical row
    # 999 to 1021 while parsing into the same stable Vine row identity.
    filler = ",,,,,,,,,,\n"
    first_payload = (header + filler * 997 + same).encode()
    moved_payload = (header + filler * 1019 + same).encode()
    assert first_payload.decode().splitlines().index(same.strip()) + 1 == 999
    assert moved_payload.decode().splitlines().index(same.strip()) + 1 == 1021

    def _discover(self, *, asin=None, **kwargs):  # noqa: ANN001
        return {"status": "fetched", "asin": asin, "title": "Portable Work Light", "images": ["https://images.example/portable-light.jpg"], "product_facts": {"title": "Portable Work Light", "brand": "Acme", "feature_bullets": ["Steel body", "Portable lighting"], "current_price": 19.99}}
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", _discover)

    batch_a = service.create_batch_from_upload(db_session, current_user=user, filename="row-999.csv", file_bytes=first_payload, reference_date=date(2026, 5, 5))
    item_a = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_a.id, VineImportItem.asin == "B0ROWIMPORT1").one()
    result_a = service.create_listing_drafts(db_session, batch=batch_a, item_ids=[item_a.id], fetch_media_first=False, allow_drafts_without_media=True)
    assert result_a["created"] == 1
    listing_a_id = item_a.listing_id

    batch_b = service.create_batch_from_upload(db_session, current_user=user, filename="row-1021.csv", file_bytes=moved_payload, reference_date=date(2026, 5, 5))
    item_b = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_b.id, VineImportItem.asin == "B0ROWIMPORT1").one()
    assert service._is_duplicate_vine_item(item_b)
    result_b = service.create_listing_drafts(db_session, batch=batch_b, item_ids=[item_b.id], fetch_media_first=False, allow_drafts_without_media=True)
    db_session.refresh(item_b)
    assert result_b["created"] == 0 and item_b.listing_id == listing_a_id

    different = "Portable Work Light Pro,B0ROWIMPORT2,01/01/2025,ROW-ORDER-2,Acme,Lighting,ordered,07/01/2025,https://www.amazon.com/dp/B0ROWIMPORT2,19.99\n"
    different_payload = (header + filler * 1019 + different).encode()
    batch_c = service.create_batch_from_upload(db_session, current_user=user, filename="different-asin-row-1021.csv", file_bytes=different_payload, reference_date=date(2026, 5, 5))
    item_c = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_c.id, VineImportItem.asin == "B0ROWIMPORT2").one()
    assert not service._is_duplicate_vine_item(item_c)
    result_c = service.create_listing_drafts(db_session, batch=batch_c, item_ids=[item_c.id], fetch_media_first=False, allow_drafts_without_media=True)
    assert result_c["created"] == 1
    listings = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").all()
    assert len(listings) == 2 and item_c.listing_id != listing_a_id
    assert {item.batch_id for item in (item_a, item_b, item_c)} == {batch_a.id, batch_b.id, batch_c.id}


def test_vine_duplicate_detection_uses_order_identity_when_report_fields_change(db_session):
    service = VineImportService()
    user = User(email=f"vine-order-identity-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    header = "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
    first = "Compact Tool Kit,B0ORDERMATCH1,01/01/2025,ORDER-IDENTITY-1,Acme,Tools,ordered,07/01/2025,https://www.amazon.com/dp/B0ORDERMATCH1,19.99\n"
    revised = "Compact Tool Kit - Updated,B0ORDERMATCH1,01/01/2025,ORDER-IDENTITY-1,Acme,Tools,shipped,07/03/2025,https://www.amazon.com/dp/B0ORDERMATCH1,24.99\n"
    first_batch = service.create_batch_from_upload(
        db_session, current_user=user, filename="first.csv", file_bytes=(header + first).encode(), reference_date=date(2026, 5, 5)
    )
    first_item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == first_batch.id).one()
    second_batch = service.create_batch_from_upload(
        db_session, current_user=user, filename="revised.csv", file_bytes=(header + revised).encode(), reference_date=date(2026, 5, 5)
    )
    second_item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == second_batch.id).one()
    assert service._is_duplicate_vine_item(second_item)
    assert second_batch.stats_json["rows_duplicate"] == 1
    assert second_batch.stats_json["rows_new"] == 0
    assert "order number matches" not in " ".join(second_item.parse_warnings_json or [])


def test_vine_parser_collapses_repeated_order_rows_inside_same_file(db_session):
    service = VineImportService()
    user = User(email=f"vine-same-file-dedupe-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    header = "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
    row = "Compact Tool Kit,B0SAMEFILE01,01/01/2025,ORDER-SAME-FILE,Acme,Tools,ordered,07/01/2025,https://www.amazon.com/dp/B0SAMEFILE01,19.99\n"
    revised = "Compact Tool Kit updated,B0SAMEFILE01,01/01/2025,ORDER-SAME-FILE,Acme,Tools,shipped,07/03/2025,https://www.amazon.com/dp/B0SAMEFILE01,24.99\n"
    batch = service.create_batch_from_upload(
        db_session, current_user=user, filename="repeated.csv", file_bytes=(header + row + revised).encode(), reference_date=date(2026, 5, 5)
    )
    rows = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).order_by(VineImportItem.id.asc()).all()
    # Parser-level repeated order normalization runs before import-row
    # classification, including when mutable report columns differ.
    assert len(rows) == 1
    assert not service._is_duplicate_vine_item(rows[0])
    assert batch.stats_json["rows_duplicate"] == 0
    assert batch.stats_json["rows_new"] == 1


def test_vine_order_identity_asin_conflict_is_skipped_for_operator_review(db_session):
    service = VineImportService()
    user = User(email=f"vine-order-conflict-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    header = "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
    first = "Compact Tool Kit,B0ORDERMATCH1,01/01/2025,ORDER-IDENTITY-2,Acme,Tools,ordered,07/01/2025,https://www.amazon.com/dp/B0ORDERMATCH1,19.99\n"
    conflicting = "Different item,B0ORDERMATCH2,01/01/2025,ORDER-IDENTITY-2,Acme,Tools,ordered,07/01/2025,https://www.amazon.com/dp/B0ORDERMATCH2,19.99\n"
    first_batch = service.create_batch_from_upload(
        db_session, current_user=user, filename="first.csv", file_bytes=(header + first).encode(), reference_date=date(2026, 5, 5)
    )
    second_batch = service.create_batch_from_upload(
        db_session, current_user=user, filename="conflicting.csv", file_bytes=(header + conflicting).encode(), reference_date=date(2026, 5, 5)
    )
    item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == second_batch.id).one()
    assert service._is_duplicate_vine_item(item)
    assert any("ASIN differs" in warning for warning in item.parse_warnings_json or [])
    result = service.auto_build_batch_drafts(db_session, batch=second_batch, new_only=True, include_cancelled=True)
    assert result["draft_result"]["created"] == 0
    assert result["duplicates_skipped"] == 1
    assert db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").count() == 0


def test_vine_import_workers_use_isolated_nonpublishing_queue():
    from app.workers.celery_app import celery_app

    assert celery_app.conf.task_routes["build_vine_batch_drafts"]["queue"] == "posterpro-vine"
    assert celery_app.conf.task_routes["repair_recent_vine_images"]["queue"] == "posterpro-vine"


def test_vine_fingerprint_ignores_spreadsheet_row_position_and_distinguishes_asin():
    service = VineImportService()
    base = {
        "ASIN": "B0ROWMOVE01",
        "Product Name": "Example storage organizer",
        "Order Number": "111-2222222-3333333",
        "Order Type": "Vine",
        "Order Date": "2026-09-01",
        "Estimated Tax Value": "$12.00",
        "Brand": "Example",
        "Category": "Office",
        "Item URL": "https://www.amazon.com/dp/B0ROWMOVE01",
    }
    moved = {**base, "source_row": 1021}
    changed = {**base, "ASIN": "B0ROWMOVE02", "Item URL": "https://www.amazon.com/dp/B0ROWMOVE02"}
    assert service._vine_row_fingerprint(base) == service._vine_row_fingerprint(moved)
    assert service._vine_row_fingerprint(base) != service._vine_row_fingerprint(changed)


def test_synthetic_new_vine_batch_is_quality_ready_on_first_pass(db_session, monkeypatch):
    """Acceptance proof for the normal import path before repair beat work."""
    user = User(email=f"vine-synthetic-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="synthetic-next.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.flush()
    asins = ["B000SYNTHA", "B000SYNTHB", "B000SYNTHC", "B000SYNTHD", "B000SYNTHE", "B000SYNTHF"]
    names = ["Known Desk Lamp", "New Ceramic Mug", "Portable Pool Pump", "RV Organizer", "Durable Evidence Tool", "Image Missing Widget"]
    items = [VineImportItem(batch_id=batch.id, user_id=user.id, asin=asin, product_name=name,
                            order_number=f"SYN-{idx}", order_type="ORDER", estimated_tax_value=etv,
                            eligibility_status="eligible") for idx, (asin, name, etv) in enumerate(zip(asins, names, [10, 20, 30, 45, 15, 12]), start=1)]
    db_session.add_all(items)
    db_session.commit()

    def _discover(self, *, asin=None, **kwargs):  # noqa: ANN001
        facts = {"title": names[asins.index(asin)], "brand": "Synthetic Brand",
                 "feature_bullets": ["Durable construction", "Designed for everyday use"],
                 "specifications": {"Material": "Steel"},
                 "price_source": "asin_product_offer_widget_v2",
                 "current_price": 12.50 if asin == asins[3] else 24.99,
                 "product_type": "Pool Pump" if asin == asins[2] else "Accessory"}
        return {"status": "fetched", "asin": asin, "title": facts["title"],
                "source_page_url": f"https://amazon.example/dp/{asin}",
                "images": [] if asin == asins[5] else [f"https://images.example/{asin}.jpg"],
                "product_facts": facts}

    def _repair(self, db, **kwargs):  # noqa: ANN001
        return {"updated": 0, "listing_ids": kwargs.get("listing_ids") or []}

    def _preflight(self, db, listing, marketplace):  # noqa: ANN001
        blocked = not bool(listing.image_urls)
        under = float(listing.listing_price or 0) < 25
        return {"listing_id": listing.id, "marketplace": marketplace,
                "status": "blocked" if blocked else "ready_with_warnings",
                "blockers": ([{"code": "EBAY_IMAGE_URL_INVALID", "field": "image_urls", "message": "No usable source image"}] if blocked else []),
                "warnings": [] if blocked else [{"code": "EBAY_CATEGORY_METADATA_UNAVAILABLE", "message": "Synthetic taxonomy"}],
                "policy_summary": {"fulfillment_policy_validation": {
                    "valid": True, "policy_id": "266212013013" if under else "260642879013",
                    "buyer_pays_shipping": under, "free_shipping": not under,
                    "services": [{"service": "USPSParcel", "cost_type": "FLAT_RATE" if under else "CALCULATED",
                                  "buyer_responsible": under, "free_shipping": not under, "charge": 8.49 if under else 0}],
                }},
                "category_summary": {"category_id": str(listing.category_id or "123"), "leaf_verified": True},
                "last_checked_at": datetime.now(UTC), "payload_preview": {"payload": {}}}

    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", _discover)
    monkeypatch.setattr(VineImportService, "repair_vine_listing_images", _repair)
    monkeypatch.setattr("app.services.marketplace_preflight.MarketplacePreflightService.preflight_listing", _preflight)

    result = VineImportService().auto_build_batch_drafts(db_session, batch=batch, new_only=False, include_cancelled=True)
    listings = db_session.query(Listing).filter(Listing.user_id == user.id, Listing.source_type == "amazon_vine").order_by(Listing.id).all()
    assert len(listings) == 6
    assert result["preflight_result"]["count"] == 6
    assert all(listing.needs_review for listing in listings if listing.image_urls)
    missing = next(listing for listing in listings if not listing.image_urls)
    assert missing.processing_state == "needs_attention" and missing.needs_review is False
    priced = next(listing for listing in listings if listing.title == "RV Organizer")
    assert priced.listing_price == 12.50  # exact matched Amazon offer is the default asking price
    assert priced.marketplace_data["pricing_analysis"]["reference_market_price"] == 12.50
    pool = next(listing for listing in listings if listing.title == "Portable Pool Pump")
    assert "Pool" in (pool.category_suggestion or "")
    assert len((pool.description or "").split()) >= 8


def test_first_pass_uses_real_preflight_contract_and_persists_ebay_cache(db_session, monkeypatch):
    user = User(email=f"vine-preflight-contract-{uuid4()}@example.com", role="owner", is_admin=True)
    user.settings_json = {"ebay_marketplace_policy_settings": {"payment_policy_id": "p", "fulfillment_policy_id": "f", "return_policy_id": "r", "merchant_location_key": "loc", "package_weight_required": False, "package_dimensions_required": False}}
    db_session.add(user); db_session.flush()
    account = MarketplaceAccount(user_id=user.id, marketplace="ebay", external_account_id="contract-account", access_token="token", refresh_token="refresh")
    db_session.add(account); db_session.commit()

    async def fake_account(_user_id, _db): return account
    async def fake_category(_listing, _account, marketplace_id="EBAY_US"): return {"categoryId": "30090", "categoryName": "Office Supplies"}
    async def fake_aspects(_db, _account, category_id, marketplace_id="EBAY_US", force_refresh=False): return ({"aspects": []}, "live", True)
    async def fake_policies(_token, marketplace_id="EBAY_US", create_if_missing=False): return {"paymentPolicyId": "p", "fulfillmentPolicyId": "f", "returnPolicyId": "r"}
    monkeypatch.setattr("app.services.ebay_service.get_or_refresh_account", fake_account)
    monkeypatch.setattr("app.services.ebay_service.suggest_ebay_category", fake_category)
    monkeypatch.setattr("app.services.ebay_service._cached_category_aspects", fake_aspects)
    monkeypatch.setattr("app.services.ebay_service.get_business_policy_ids", fake_policies)
    monkeypatch.setattr("app.services.ebay_service._build_ebay_image_urls", lambda _listing: ["https://images.example/contract.jpg"])
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda _self, *, asin=None, **kwargs: {"status": "fetched", "asin": asin, "title": "Contract item", "images": ["https://images.example/contract.jpg"], "product_facts": {"title": "Contract item", "brand": "Contract Co", "feature_bullets": ["Steel construction", "Compact design"], "current_price": 19.0}})
    monkeypatch.setattr(VineImportService, "repair_vine_listing_images", lambda _self, _db, **kwargs: {"updated": 0, "listing_ids": kwargs.get("listing_ids") or []})
    batch = VineImportBatch(user_id=user.id, filename="contract.csv", source_type="csv")
    db_session.add(batch); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000CONTRACT", product_name="Contract item", order_number="CONTRACT-1", order_type="ORDER", eligibility_status="eligible", estimated_tax_value=19.0)
    db_session.add(item); db_session.commit()

    result = VineImportService().auto_build_batch_drafts(db_session, batch=batch, new_only=False, include_cancelled=True)
    assert result["preflight_result"]["count"] == 1
    listing_id = result["listing_ids"][0]
    refreshed = db_session.get(Listing, listing_id)
    fresh = result["preflight_result"]["results"][0]
    assert fresh["status"] in {"ready", "ready_with_warnings", "blocked"}
    cached = (refreshed.marketplace_data or {}).get("marketplace_preflight", {}).get("by_marketplace", {}).get("ebay")
    assert cached is not None and cached["marketplace"] == "ebay"
    is_blocked = bool(fresh["blockers"])
    assert refreshed.processing_state == ("needs_attention" if is_blocked else "complete")
    assert refreshed.needs_review is (not is_blocked)
    assert bool(refreshed.processing_blocking_reason) is is_blocked


def test_vine_finalization_recomputes_stale_blockers_before_review_queue(db_session, monkeypatch):
    from datetime import UTC, datetime
    from app.services.marketplace_preflight import MarketplacePreflightService
    from app.api.routes import _listing_bucket

    user = User(email=f"vine-finalize-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="finalize.csv", source_type="csv")
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status=ListingStatus.PROCESSED,
        processing_state="needs_attention",
        processing_blocking_reason="DESCRIPTION_INADEQUATE from a previous version",
        needs_review=False,
        title="Durable Evidence Workshop Tool",
        description="Durable Evidence Workshop Tool is a steel workshop tool with a 40 lb rated capacity. It includes a mounting bracket and installation hardware; confirm fit and package contents before use. Condition: New.",
        listing_price=24.0,
        suggested_price=24.0,
        buy_it_now_price=24.0,
        quantity=1,
        condition="New",
        category_id="30090",
        category_suggestion="Office Supplies > Workshop Tools",
        image_urls=["/media/amazon-vine/durable-tool.jpg"],
        listing_images=[{"storage_path": "/media/amazon-vine/durable-tool.jpg", "operator_state": "approved", "is_reference": False, "is_primary": True}],
        item_specifics={"Brand": "Evidence Co", "Material": "Steel", "Capacity": "40 lb", "Type": "Workshop tool"},
        source_metadata={"asin": "B000FINALIZE", "amazon_product_facts": {
        "title": "Durable Evidence Workshop Tool", "brand": "Evidence Co", "current_price": 24.0,
        "price_source": "asin_product_offer_widget_v2",
            "product_type": "Workshop tool", "material": "Steel", "capacity": "40 lb",
            "feature_bullets": ["Steel workshop tool with 40 lb capacity"],
            "specifications": {"Material": "Steel", "Capacity": "40 lb", "Included Components": "Mounting bracket; installation hardware"},
        }},
        marketplace_data={"marketplace_preflight": {"by_marketplace": {"ebay": {
            "marketplace": "ebay", "status": "blocked", "blockers": [{"code": "DESCRIPTION_INADEQUATE"}], "blocker_codes": ["DESCRIPTION_INADEQUATE"]
        }}}},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000FINALIZE", product_name="Durable Evidence Workshop Tool", estimated_tax_value=30.0, listing_id=listing.id, inventory_item_id=listing.id, eligibility_status="eligible")
    db_session.add(item); db_session.commit()

    fresh = {
        "marketplace": "ebay", "status": "ready_with_warnings", "blockers": [],
        "warnings": [{"code": "OPTIONAL_INFO", "message": "Optional field can be reviewed."}],
        "policy_summary": {"fulfillment_policy_validation": {
            "valid": True, "policy_id": "266212013013", "buyer_pays_shipping": True,
            "free_shipping": False, "services": [{"service": "USPSParcel", "cost_type": "FLAT_RATE", "free_shipping": False, "charge": 8.49}],
        }},
        "category_summary": {"category_id": "30090", "leaf_verified": True},
        "payload_preview": {"payload": {"title": listing.title}}, "last_checked_at": datetime.now(UTC),
    }
    def fake_preflight(_service, _db, candidate, marketplace):
        result = {**fresh, "marketplace": marketplace}
        build_marketplace_payload(candidate, marketplace)
        result["execution_payload_hash"] = compute_payload_hash(build_marketplace_payload(candidate, marketplace))
        return result

    monkeypatch.setattr(MarketplacePreflightService, "preflight_listing", fake_preflight)

    result = VineImportService().preflight_batch_drafts(db_session, batch=batch, listing_ids=[listing.id])
    db_session.refresh(listing)
    cached = listing.marketplace_data["marketplace_preflight"]["by_marketplace"]["ebay"]
    assert result["results"][0]["blockers"] == []
    assert listing.processing_state == "complete"
    assert listing.needs_review is True
    assert listing.processing_blocking_reason is None
    assert cached["status"] == "ready_with_warnings" and cached["blockers"] == []
    from app.services.canonical_readiness import canonical_listing_readiness
    readiness = canonical_listing_readiness(listing)
    assert readiness["review_required"] is True
    assert readiness["destination_preflight_pending"] is True
    assert _listing_bucket(listing) == "review"


def test_vine_mirror_dimensions_map_amazon_length_to_required_ebay_height(db_session, monkeypatch):
    from app.services.marketplace_preflight import MarketplacePreflightService

    user = User(email=f"vine-mirror-dimensions-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="mirror.csv", source_type="csv")
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status=ListingStatus.PROCESSED,
        title='Framed Wall Mirror, 24"x36"',
        description="Framed Wall Mirror, 24 x 36 inches. The solid-wood frame surrounds an irregular mirror intended for wall display. Confirm mounting hardware and final placement before installation.",
        listing_price=119.0,
        suggested_price=119.0,
        quantity=1,
        condition="New",
        category_suggestion="Home & Garden > Home Décor > Mirrors",
        category_id="20580",
        image_urls=["/media/vine/mirror.jpg"],
        listing_images=[{"storage_path": "/media/vine/mirror.jpg", "operator_state": "approved", "is_reference": False, "is_primary": True}],
        item_specifics={"Brand": "Gessolane", "Product Dimensions": '36"L x 24"W'},
        source_metadata={"asin": "B0MIRRORDIM", "amazon_product_facts": {
            "title": 'Framed Wall Mirror, 24"x36"', "brand": "Gessolane", "product_type": "wall mirror",
            "current_price": 119.0, "price_source": "asin_product_offer_widget_v2",
            "dimensions": {"length": 36.0, "width": 24.0, "height": None, "unit": "in", "dimension_type": "product", "raw_text": '36"L x 24"W'},
            "specifications": {"Product Dimensions": '36"L x 24"W', "Material": "Solid wood", "Mounting Type": "Wall mount", "Item Weight": "18 pounds"},
            "feature_bullets": ["Solid-wood framed wall mirror", "Irregular profile for wall display"],
        }},
        marketplace_data={},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B0MIRRORDIM", product_name=listing.title, listing_id=listing.id, eligibility_status="eligible")
    db_session.add(item); db_session.commit()

    def fake_preflight(_service, _db, candidate, _marketplace):
        missing = not candidate.item_specifics.get("Item Height")
        blockers = [{"code": "EBAY_REQUIRED_ASPECT_MISSING", "field": "item_specifics.Item Height", "message": "Item Height is required."}] if missing else []
        return {"marketplace": "ebay", "status": "blocked" if blockers else "ready", "blockers": blockers, "warnings": []}

    monkeypatch.setattr(MarketplacePreflightService, "preflight_listing", fake_preflight)
    result = VineImportService().preflight_batch_drafts(db_session, batch=batch, listing_ids=[listing.id])
    db_session.refresh(listing)

    assert result["results"][0]["blockers"] == []
    assert listing.item_specifics["Item Height"] == "36 in"
    assert listing.item_specifics["Item Width"] == "24 in"
    assert listing.marketplace_data["ebay_item_specifics_provenance"]["Item Height"] == "amazon_product_dimensions_category_mapping"
    assert listing.processing_state == "complete" and listing.needs_review is True


def test_vine_stale_or_ineligible_image_preflight_does_not_claim_active_processing():
    from datetime import UTC, datetime
    from app.api.routes import _listing_bucket

    listing = Listing(
        id=991001,
        status=ListingStatus.PROCESSED,
        source_type="amazon_vine",
        title="Supported Product Name with Useful Identity",
        description="Supported Product Name with Useful Identity. This item includes a documented mounting bracket and a steel body sized for standard workshop use. Condition: New.",
        category_suggestion="Tools > Workshop Equipment",
        category_id="12345",
        condition="New",
        quantity=1,
        listing_price=24.0,
        image_urls=["/media/example.jpg"],
        needs_review=True,
        processing_state="complete",
        source_metadata={"asin": "B000READY", "amazon_product_facts": {"brand": "Example Co"}, "recovery": {"operator_locked_fields": ["listing_price"]}},
        marketplace_data={"targets": ["ebay"], "pricing_analysis": {"provenance": "operator", "price_source": "operator_override"}, "marketplace_preflight": {"by_marketplace": {"ebay": {
            "status": "ready_with_warnings", "blockers": [], "blocker_count": 0, "warnings": [],
            "last_checked_at": datetime.now(UTC).isoformat(),
            "policy_summary": {"fulfillment_policy_validation": {
                "valid": True, "policy_id": "266212013013", "buyer_pays_shipping": True,
                "free_shipping": False, "services": [{"service": "USPSParcel", "cost_type": "FLAT_RATE", "free_shipping": False, "charge": 8.49}],
            }},
            "category_summary": {"category_id": "12345", "leaf_verified": True},
        }}}},
    )
    preflight = listing.marketplace_data["marketplace_preflight"]["by_marketplace"]["ebay"]
    preflight.update({
        "marketplace": "ebay", "last_checked_at": datetime.now(UTC).isoformat(),
        "policy_summary": {"fulfillment_policy_validation": {
            "valid": True, "policy_id": "266212013013", "buyer_pays_shipping": True,
            "free_shipping": False, "services": [{"service": "USPSParcel", "cost_type": "FLAT_RATE", "free_shipping": False, "charge": 8.49}],
        }},
        "category_summary": {"category_id": "12345", "leaf_verified": True},
    })
    listing.marketplace_descriptions = {key: listing.description for key in ("canonical", "ebay", "facebook", "mercari", "poshmark", "vinted")}
    build_marketplace_payload(listing, "ebay")
    preflight["execution_payload_hash"] = compute_payload_hash(build_marketplace_payload(listing, "ebay"))

    assert _listing_bucket(listing) == "review"


def test_vine_discovery_exception_preserves_draft_and_continues_batch(db_session, monkeypatch):
    user = User(email=f"vine-fetch-exception-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="partial-images.csv", source_type="csv")
    db_session.add(batch); db_session.flush()
    first = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000FAIL001", product_name="First boxed product", eligibility_status="eligible")
    second = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000OK0002", product_name="Second boxed product", eligibility_status="eligible")
    db_session.add_all([first, second]); db_session.commit()

    def discover(_self, *, asin=None, **_kwargs):
        if asin == "B000FAIL001":
            raise TimeoutError("source unavailable")
        return {"status": "fetched", "asin": asin, "images": ["https://images.example/second.jpg"], "product_facts": {}}

    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", discover)
    result = VineImportService().create_listing_drafts(
        db_session, batch=batch, item_ids=[first.id, second.id], fetch_media_first=False,
        allow_drafts_without_media=True,
    )
    db_session.refresh(first); db_session.refresh(second)
    first_listing = db_session.get(Listing, first.listing_id)
    second_listing = db_session.get(Listing, second.listing_id)

    assert result["created"] == 2
    assert first_listing is not None and first_listing.status == ListingStatus.draft
    assert "enrichment failed" in str(first.parse_warnings_json).lower()
    assert "TimeoutError" in str(first.parse_warnings_json)
    assert first.media_status == "pending_retry"
    assert second_listing is not None and second_listing.status == ListingStatus.draft
    assert second_listing.image_urls == ["https://images.example/second.jpg"]


def test_vine_missing_images_remain_retryable_draft_not_needs_attention(db_session, monkeypatch):
    user = User(email=f"vine-image-wait-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="image-wait.csv", source_type="csv")
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Image Pending Item", description="A boxed product draft with durable source identity.", status=ListingStatus.draft)
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000WAIT001", product_name=listing.title, listing_id=listing.id, inventory_item_id=listing.id, eligibility_status="eligible", media_status="pending_retry")
    db_session.add(item); db_session.commit()

    from app.services.marketplace_preflight import MarketplacePreflightService

    monkeypatch.setattr(VineImportService, "_finalize_vine_listing_content", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(VineImportService, "_resolve_vine_local_leaf", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(VineImportService, "_persist_vine_taxonomy_resolution", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(VineImportService, "_vine_description_issue", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("app.services.vine_import_service.canonical_listing_readiness", lambda *_args, **_kwargs: {"canonical_product_complete": False, "blocking_reasons": ["No images attached"]})
    monkeypatch.setattr(MarketplacePreflightService, "preflight_listing", lambda *_args, **_kwargs: {
        "marketplace": "ebay", "status": "blocked", "warnings": [], "readiness_summary": {},
        "blockers": [{"code": "EBAY_IMAGES_MISSING", "message": "eBay publication requires at least one product image."}],
    })
    monkeypatch.setattr(MarketplacePreflightService, "cache_preflight_summary", lambda *_args, **_kwargs: None)

    result = VineImportService().preflight_batch_drafts(db_session, batch=batch, listing_ids=[listing.id])
    db_session.refresh(listing)

    assert result["count"] == 1
    assert listing.status == ListingStatus.draft
    assert listing.processing_state == "retry"
    assert listing.processing_stage == "image_enrichment"
    assert listing.processing_next_retry_at is not None
    assert "image" in listing.processing_blocking_reason.lower()
    assert listing.processing_stage == "image_enrichment"
    assert listing.needs_review is False
    assert listing.processing_blocking_reason == "No images attached"


def test_vine_update_preserves_durable_facts_when_discovery_is_empty(db_session, monkeypatch):
    user = User(email=f"vine-durable-empty-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="durable.csv", source_type="csv")
    facts = {"title": "Durable Evidence Tool", "brand": "Evidence Co", "model": "DT-40", "current_price": 12.5, "product_type": "Workshop tool", "material": "Steel", "capacity": "40 lb", "included_components": ["mounting bracket", "hardware"], "feature_bullets": ["Steel construction", "40 lb rated capacity", "Includes mounting bracket and hardware"], "specifications": {"Material": "Steel", "Capacity": "40 lb", "Model": "DT-40"}}
    listing = Listing(user_id=user.id, source_type="amazon_vine", title="Old title", description="Durable original description with evidence.", listing_price=12.5, suggested_price=12.5, source_metadata={"amazon_product_facts": facts}, marketplace_data={"pricing_analysis": {"listing_price": 12.5}})
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000DURABLE", product_name="Durable Evidence Tool", estimated_tax_value=45, listing_id=listing.id, inventory_item_id=listing.id, eligibility_status="eligible")
    db_session.add(item); db_session.commit()
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda *args, **kwargs: {"status": "fetch_failed", "asin": "B000DURABLE", "product_facts": {}, "images": []})
    VineImportService().create_listing_drafts(db_session, batch=batch, item_ids=[item.id], fetch_media_first=False, allow_drafts_without_media=True)
    refreshed = db_session.get(Listing, listing.id)
    assert refreshed.source_metadata["amazon_product_facts"]["brand"] == "Evidence Co"
    assert refreshed.listing_price == 45
    assert refreshed.marketplace_data["pricing_analysis"]["provenance"] == "vine_etv_fallback"
    assert "Evidence Co" in (refreshed.description or "")
    from app.services.marketplace_preflight import MarketplacePreflightService
    service = MarketplacePreflightService()
    fresh = service.preflight_listing(db_session, refreshed, "ebay")
    assert fresh["marketplace"] == "ebay"
    assert not any(issue.get("code") == "DESCRIPTION_INADEQUATE" for issue in fresh["blockers"])


def test_vine_refresh_never_overwrites_operator_owned_listing_fields(db_session, monkeypatch):
    user = User(email=f"vine-operator-owned-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="operator.csv", source_type="csv")
    source = {
        "asin": "B000OPERATOR",
        "recovery": {
            "field_provenance": {
                "title": "human_operator", "description": "human_operator",
                "listing_price": "human_operator", "item_specifics": "human_operator",
                "category_id": "human_operator", "category_suggestion": "human_operator",
            },
            "operator_locked_fields": ["title", "description", "listing_price", "item_specifics", "category_id", "category_suggestion"],
        },
    }
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", title="Operator title Model OP-4",
        description="Operator-authored description for the exact OP-4 item, including its verified contents and condition.",
        listing_price=17.25, suggested_price=17.25, buy_it_now_price=17.25,
        category_id="30090", category_suggestion="Operator selected category",
        item_specifics={"Brand": "Operator Brand", "Model": "OP-4"},
        condition="New", image_urls=["/media/operator.jpg"],
        listing_images=[{"storage_path": "/media/operator.jpg", "role": "primary", "operator_state": "approved"}],
        source_metadata=source,
        marketplace_data={"pricing_analysis": {"provenance": "operator_override", "price_source": "operator_override", "listing_price": 17.25}},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000OPERATOR", product_name="Different discovered title", listing_id=listing.id, inventory_item_id=listing.id, eligibility_status="eligible")
    db_session.add(item); db_session.commit()
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda *_args, **_kwargs: {
        "status": "matched", "asin": item.asin, "confidence": "high", "images": [],
        "product_facts": {"title": "Different discovered title", "brand": "Amazon Brand", "current_price": 9.99, "price_source": "asin_product_offer_widget_v2"},
    })
    monkeypatch.setattr(VineImportService, "preflight_batch_drafts", lambda *_args, **_kwargs: {"count": 0, "results": []})

    VineImportService().create_listing_drafts(db_session, batch=batch, item_ids=[item.id], fetch_media_first=False, allow_drafts_without_media=True)
    db_session.refresh(listing)

    assert listing.title == "Operator title Model OP-4"
    assert listing.description.startswith("Operator-authored description")
    assert listing.listing_price == listing.suggested_price == listing.buy_it_now_price == 17.25
    assert listing.category_id == "30090"
    assert listing.category_suggestion == "Operator selected category"
    assert listing.item_specifics == {"Brand": "Operator Brand", "Model": "OP-4"}
    assert listing.marketplace_data["pricing_analysis"]["provenance"] == "operator_override"


def test_vine_image_repair_preserves_operator_owned_copy_and_price(db_session, monkeypatch):
    user = User(email=f"vine-image-operator-owned-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="operator-image.csv", source_type="csv")
    listing = Listing(
        user_id=user.id, source_type="amazon_vine", title="Operator title OP-9",
        description="Operator-authored description for the physical OP-9 item.",
        listing_price=18.25, suggested_price=18.25, buy_it_now_price=18.25,
        category_id="30090", category_suggestion="Operator category",
        item_specifics={"Brand": "Operator Brand", "Model": "OP-9"},
        image_urls=[], listing_images=[],
        source_metadata={"asin": "B000OP9IMG", "recovery": {
            "field_provenance": {"title": "human_operator", "description": "human_operator", "listing_price": "human_operator"},
            "operator_locked_fields": ["title", "description", "listing_price"],
        }},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(batch_id=batch.id, user_id=user.id, asin="B000OP9IMG", product_name="Different Amazon title", listing_id=listing.id, eligibility_status="eligible")
    db_session.add(item); db_session.commit()
    monkeypatch.setattr(AmazonProductDiscoveryService, "discover_for_vine_item", lambda *_args, **_kwargs: {
        "status": "matched", "asin": item.asin, "confidence": "high",
        "source_page_url": "https://www.amazon.com/dp/B000OP9IMG",
        "images": ["https://m.media-amazon.com/images/I/reference.jpg"], "image_status": "fetched",
        "product_facts": {"title": "Different Amazon title", "brand": "Amazon Brand", "current_price": 9.99},
    })

    VineImportService().repair_vine_listing_images(
        db_session, user_id=user.id, listing_ids=[listing.id], force_refresh=True,
        use_bridge_session=False,
    )
    db_session.refresh(listing)

    assert listing.title == "Operator title OP-9"
    assert listing.description == "Operator-authored description for the physical OP-9 item."
    assert listing.listing_price == listing.suggested_price == listing.buy_it_now_price == 18.25
    assert listing.image_urls == ["https://m.media-amazon.com/images/I/reference.jpg"]
    assert listing.listing_images[0]["is_reference"] is True


def test_vine_finalization_preserves_prior_non_etv_price_when_amazon_fetch_is_empty(db_session, monkeypatch):
    from app.services.marketplace_preflight import MarketplacePreflightService

    user = User(email=f"vine-price-empty-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user); db_session.flush()
    batch = VineImportBatch(user_id=user.id, filename="durable-price.csv", source_type="csv")
    facts = {
        "title": "Durable Evidence Workshop Tool",
        "brand": "Evidence Co",
        "model": "DT-40",
        "current_price": 12.5,
        "product_type": "Workshop tool",
        "material": "Steel",
        "capacity": "40 lb",
        "feature_bullets": ["Steel body supports tools up to 40 lb", "Mounting bracket included"],
        "specifications": {"Material": "Steel", "Capacity": "40 lb", "Model": "DT-40"},
    }
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status=ListingStatus.PROCESSED,
        processing_state="needs_attention",
        title="Durable Evidence Workshop Tool",
        description=("Durable Evidence Workshop Tool has a steel body rated for loads up to 40 lb. "
                     "The set includes a mounting bracket and hardware for installation. "
                     "Confirm fit and package contents before approval."),
        listing_price=12.5,
        suggested_price=12.5,
        quantity=1,
        condition="New",
        category_id="12345",
        category_suggestion="Tools > Workshop Equipment",
        image_urls=["/media/amazon-vine/durable-price.jpg"],
        listing_images=[{"storage_path": "/media/amazon-vine/durable-price.jpg", "operator_state": "approved", "is_reference": False, "is_primary": True}],
        item_specifics={"Brand": "Evidence Co", "Model": "DT-40", "Material": "Steel", "Capacity": "40 lb", "Type": "Workshop tool"},
        source_metadata={"asin": "B000DURPRICE", "amazon_product_facts": facts},
        marketplace_data={"pricing_analysis": {"listing_price": 12.5}},
    )
    db_session.add_all([batch, listing]); db_session.flush()
    item = VineImportItem(
        batch_id=batch.id,
        user_id=user.id,
        asin="B000DURPRICE",
        product_name="Durable Evidence Workshop Tool",
        estimated_tax_value=45.0,
        listing_id=listing.id,
        inventory_item_id=listing.id,
        eligibility_status="eligible",
    )
    db_session.add(item); db_session.commit()
    monkeypatch.setattr(
        AmazonProductDiscoveryService,
        "discover_for_vine_item",
        lambda *_args, **_kwargs: {"status": "fetch_failed", "asin": "B000DURPRICE", "product_facts": {}, "images": []},
    )
    monkeypatch.setattr(
        MarketplacePreflightService,
        "preflight_listing",
        lambda *_args, **_kwargs: {"marketplace": "ebay", "status": "ready_with_warnings", "blockers": [], "warnings": []},
    )

    result = VineImportService().preflight_batch_drafts(db_session, batch=batch, listing_ids=[listing.id])
    db_session.refresh(listing)

    assert result["results"][0]["blockers"] == []
    assert listing.processing_state == "complete" and listing.needs_review is True
    assert listing.listing_price == 45.0
    pricing = listing.marketplace_data["pricing_analysis"]
    assert pricing["provenance"] == "vine_etv_fallback"
    assert pricing["amazon_current_price"] is None
    assert listing.source_metadata["amazon_price_history"][-1]["value"] == 12.5


def test_vine_duplicate_import_rows_are_skipped_until_prior_listing_exists(db_session):
    service = VineImportService()
    user = User(email=f"vine-dup-skip-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    batch_a = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=build_sample_csv(),
        reference_date=date(2026, 5, 5),
    )
    item_a = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_a.id).first()
    assert item_a is not None

    batch_b = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=build_sample_csv(),
        reference_date=date(2026, 5, 5),
    )
    item_b = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_b.id).first()
    assert item_b is not None
    assert any(
        str(warning).lower().startswith("duplicate of prior vine import row") for warning in (item_b.parse_warnings_json or [])
    )

    result = service.create_listing_drafts(
        db_session,
        batch=batch_b,
        item_ids=[item_b.id],
        fetch_media_first=False,
        allow_drafts_without_media=True,
    )
    assert result["created"] == 0
    assert result["skipped"] == 1
    db_session.refresh(item_b)
    assert item_b.listing_id is None
    assert batch_b.stats_json and batch_b.stats_json.get("rows_duplicate") == 1


def test_vine_auto_build_processes_only_new_rows(db_session, monkeypatch):
    service = VineImportService()
    user = User(email=f"vine-auto-build-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    first_csv = (
        "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
        "Desk Lamp,B000CSV001,01/01/2025,123-1234567-1234567,Acme,Lighting,ordered,07/01/2025,https://www.amazon.com/dp/B000CSV001,19.99\n"
    ).encode("utf-8")
    second_csv = (
        "Product Title,ASIN,Order Date,Order Number,Brand,Category,Status,Review Deadline,Item URL,Estimated Tax Value\n"
        "Desk Lamp,B000CSV001,01/01/2025,123-1234567-1234567,Acme,Lighting,ordered,07/01/2025,https://www.amazon.com/dp/B000CSV001,19.99\n"
        "Portable Fan,B000CSV002,01/02/2025,123-1234567-7654321,Breeze,Home,ordered,07/02/2025,https://www.amazon.com/dp/B000CSV002,24.99\n"
    ).encode("utf-8")

    batch_a = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=first_csv,
        reference_date=date(2026, 5, 5),
    )
    item_a = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_a.id).first()
    assert item_a is not None

    def _fake_discover_for_vine_item(*args, **kwargs):  # noqa: ARG001
        asin = str(kwargs.get("asin") or "").strip().upper()
        title = "Desk Lamp" if asin == "B000CSV001" else "Portable Fan"
        return {
            "status": "matched",
            "confidence": "high",
            "asin": asin or "B000CSV001",
            "title": title,
            "source_page_url": f"https://www.amazon.com/dp/{asin or 'B000CSV001'}",
            "images": [f"/media/amazon-vine/{(asin or 'B000CSV001').lower()}.jpg"],
            "local_asset_ids": [],
            "image_status": "fetched",
            "description": f"{title} product page description.",
        }

    monkeypatch.setattr("app.services.amazon_product_discovery.AmazonProductDiscoveryService.discover_for_vine_item", _fake_discover_for_vine_item)
    monkeypatch.setattr(
        VineImportService,
        "repair_vine_listing_images",
        lambda self, db, **kwargs: {  # noqa: ARG005
            "updated": 0,
            "removed_unsafe": 0,
            "already_present": len(kwargs.get("listing_ids") or []),
            "missing_asin": 0,
            "bridge_refetched": 0,
            "bridge_failed": 0,
            "listing_ids": kwargs.get("listing_ids") or [],
            "batch_id": kwargs.get("batch_id"),
        },
    )

    initial_result = service.create_listing_drafts(
        db_session,
        batch=batch_a,
        item_ids=[item_a.id],
        fetch_media_first=False,
        allow_drafts_without_media=True,
    )
    assert initial_result["created"] == 1

    batch_b = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=second_csv,
        reference_date=date(2026, 5, 5),
    )
    result = service.auto_build_batch_drafts(db_session, batch=batch_b, new_only=True, include_cancelled=True)

    assert result["duplicates_skipped"] == 1
    assert result["draft_result"]["created"] == 1
    assert len(result["processed_item_ids"]) == 1
    assert len(result["listing_ids"]) == 1

    batch_b_items = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch_b.id).order_by(VineImportItem.id.asc()).all()
    assert len(batch_b_items) == 2
    duplicate_item = next(item for item in batch_b_items if item.asin == "B000CSV001")
    new_item = next(item for item in batch_b_items if item.asin == "B000CSV002")
    assert duplicate_item.listing_id is None
    assert new_item.listing_id is not None


def test_reimported_archived_vine_listing_is_never_reactivated(db_session):
    user = User(email=f"vine-archived-reimport-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.csv",
        file_bytes=build_sample_csv(),
        reference_date=date(2026, 5, 5),
    )
    item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).first()
    assert item is not None
    service.create_inventory_records(db_session, batch=batch, item_ids=[item.id], include_locked=True)
    listing = db_session.get(Listing, item.inventory_item_id)
    assert listing is not None
    listing.status = ListingStatus.archived
    listing.needs_review = False
    listing.custom_labels = list(dict.fromkeys([*(listing.custom_labels or []), "archived_vine"]))
    listing.title = "Owner archived product; preserve this record"
    db_session.flush()
    before_labels = list(listing.custom_labels)

    result = service.create_listing_drafts(
        db_session,
        batch=batch,
        item_ids=[item.id],
        fetch_media_first=False,
        allow_drafts_without_media=True,
    )

    db_session.refresh(listing)
    assert result["created"] == 0
    assert result["updated"] == 0
    assert result["skipped"] == 1
    assert listing.status == ListingStatus.archived
    assert listing.needs_review is False
    assert listing.custom_labels == before_labels
    assert listing.title == "Owner archived product; preserve this record"


def test_upload_vine_report_triggers_auto_build_new_only(db_session, monkeypatch):
    settings.amazon_vine_import_enabled = True
    owner = User(email=f"vine-upload-autobuild-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    seen: dict[str, object] = {}
    queued: dict[str, object] = {}

    def _fake_auto_build(db, *, batch, item_ids, new_only, include_cancelled):  # noqa: ANN001
        seen["batch_id"] = batch.id
        seen["item_ids"] = item_ids
        seen["new_only"] = new_only
        seen["include_cancelled"] = include_cancelled
        batch.stats_json = {
            **(batch.stats_json or {}),
            "auto_build_processed": 1,
        }
        db.add(batch)
        db.commit()
        return {
            "batch_id": batch.id,
            "processed_item_ids": [],
            "listing_ids": [],
            "new_only": new_only,
            "duplicates_skipped": 0,
            "draft_result": {"created": 0, "updated": 0, "skipped": 0, "created_listing_ids": []},
            "repair_result": {"updated": 0, "removed_unsafe": 0, "already_present": 0, "missing_asin": 0, "bridge_refetched": 0, "bridge_failed": 0},
        }

    monkeypatch.setattr("app.api.vine_imports.service.auto_build_batch_drafts", _fake_auto_build)
    monkeypatch.setattr("app.api.vine_imports.repair_recent_vine_images_task.delay", lambda user_id: queued.setdefault("user_id", user_id))

    upload = UploadFile(filename="vine.xlsx", file=BytesIO(build_sample_xlsx()))
    batch = asyncio.run(upload_vine_report(file=upload, db=db_session, current_user=owner))

    assert seen["batch_id"] == batch.id
    assert seen["item_ids"] is None
    assert seen["new_only"] is True
    assert seen["include_cancelled"] is True
    assert batch.stats_json and batch.stats_json.get("auto_build_processed") == 1
    assert queued["user_id"] == owner.id


def test_auto_build_vine_drafts_triggers_background_retry(db_session, monkeypatch):
    user = User(email=f"vine-auto-build-retry-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    batch = VineImportBatch(user_id=user.id, filename="vine.xlsx", source_type="xlsx")
    db_session.add(batch)
    db_session.commit()
    db_session.refresh(batch)

    queued: dict[str, object] = {}

    def _fake_auto_build(db, *, batch, item_ids, new_only, include_cancelled):  # noqa: ANN001
        return {
            "batch_id": batch.id,
            "processed_item_ids": [],
            "listing_ids": [],
            "new_only": new_only,
            "duplicates_skipped": 0,
            "draft_result": {"created": 0, "updated": 0, "skipped": 0, "created_listing_ids": []},
            "repair_result": {"updated": 0, "removed_unsafe": 0, "already_present": 0, "missing_asin": 0, "bridge_refetched": 0, "bridge_failed": 0},
        }

    monkeypatch.setattr("app.api.vine_imports.service.auto_build_batch_drafts", _fake_auto_build)
    monkeypatch.setattr("app.api.vine_imports.repair_recent_vine_images_task.delay", lambda user_id: queued.setdefault("user_id", user_id))

    payload = VineImportActionRequest(new_only=True, include_cancelled=True)
    result = auto_build_vine_drafts(batch_id=batch.id, payload=payload, db=db_session, current_user=user)

    assert result["batch_id"] == batch.id
    assert queued["user_id"] == user.id


def test_upload_vine_report_emits_process_notifications(db_session, monkeypatch):
    settings.amazon_vine_import_enabled = True
    owner = User(email=f"vine-upload-notify-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    def _fake_auto_build(db, *, batch, item_ids, new_only, include_cancelled):  # noqa: ANN001
        batch.stats_json = {**(batch.stats_json or {}), "auto_build_processed": 1}
        db.add(batch)
        db.commit()
        return {
            "batch_id": batch.id,
            "processed_item_ids": [],
            "listing_ids": [],
            "new_only": new_only,
            "duplicates_skipped": 0,
            "draft_result": {"created": 0, "updated": 0, "skipped": 0, "created_listing_ids": []},
            "repair_result": {"updated": 0, "removed_unsafe": 0, "already_present": 0, "missing_asin": 0, "bridge_refetched": 0, "bridge_failed": 0},
        }

    monkeypatch.setattr("app.api.vine_imports.service.auto_build_batch_drafts", _fake_auto_build)

    upload = UploadFile(filename="vine.xlsx", file=BytesIO(build_sample_xlsx()))
    batch = asyncio.run(upload_vine_report(file=upload, db=db_session, current_user=owner))

    notifications = db_session.query(IntakeNotification).filter(IntakeNotification.user_id == owner.id).order_by(IntakeNotification.id.asc()).all()
    types = [notification.notification_type for notification in notifications]
    titles = [notification.title for notification in notifications]
    assert "vine_import" in types
    assert any("upload received" in title.lower() for title in titles)
    assert any("draft build started" in title.lower() for title in titles)
    assert any("draft build complete" in title.lower() for title in titles)
    assert batch.stats_json and batch.stats_json.get("auto_build_processed") == 1


def test_upload_vine_report_with_lock_enforcement_disabled_treats_locked_rows_as_informational(db_session):
    settings.amazon_vine_import_enabled = True
    owner = User(email=f"vine-upload-lock-off-{uuid4()}@example.com", role="owner", is_admin=True)
    owner.settings_json = {"vine_preferences": {"enforce_six_month_lock": False}}
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=owner,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )

    imported_rows = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id).all()
    assert imported_rows
    assert any(
        "lock enforcement is disabled" in " ".join(item.parse_warnings_json or []).lower()
        for item in imported_rows
    )


def test_repair_vine_images_route_maps_item_ids_to_listing_ids(db_session, monkeypatch):
    user = User(email=f"vine-route-repair-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    service = VineImportService()
    batch = service.create_batch_from_upload(
        db_session,
        current_user=user,
        filename="vine.xlsx",
        file_bytes=build_sample_xlsx(),
        reference_date=date(2026, 5, 5),
    )
    item = db_session.query(VineImportItem).filter(VineImportItem.batch_id == batch.id, VineImportItem.eligibility_status == "eligible").first()
    assert item is not None
    service.create_inventory_records(db_session, batch=batch, item_ids=[item.id], include_locked=True)
    draft_result = service.create_listing_drafts(db_session, batch=batch, item_ids=[item.id], allow_drafts_without_media=True)
    assert draft_result["created"] + draft_result["updated"] == 1
    db_session.refresh(item)
    assert item.listing_id is not None

    captured = {}

    def _fake_repair(*args, **kwargs):
        captured["listing_ids"] = kwargs.get("listing_ids")
        return {"updated": 1, "listing_ids": kwargs.get("listing_ids") or []}

    monkeypatch.setattr("app.api.vine_imports.service.repair_vine_listing_images", _fake_repair)

    result = repair_vine_images(
        batch_id=batch.id,
        payload=VineImportActionRequest(item_ids=[item.id]),
        db=db_session,
        current_user=user,
    )

    assert captured["listing_ids"] == [item.listing_id]
    assert result["listing_ids"] == [item.listing_id]


def test_upload_vine_report_returns_400_for_unexpected_parse_errors(monkeypatch, db_session):
    settings.amazon_vine_import_enabled = True
    owner = User(email=f"vine-upload-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(owner)
    db_session.commit()
    db_session.refresh(owner)

    def _raise_unexpected(*args, **kwargs):
        raise RuntimeError("parser exploded")

    monkeypatch.setattr("app.api.vine_imports.service.create_batch_from_upload", _raise_unexpected)
    upload = UploadFile(filename="vine.xlsx", file=BytesIO(build_sample_xlsx()))

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(upload_vine_report(file=upload, db=db_session, current_user=owner))
    assert exc_info.value.status_code == 400
    assert "Vine report upload failed: parser exploded" in str(exc_info.value.detail)
def test_generated_description_rejects_marketplace_metadata_noise():
    from app.services.vine_import_service import VineImportService
    assert VineImportService._description_contains_source_noise("Useful product. Best Sellers Rank: #10")
    assert VineImportService._description_contains_source_noise("Useful product. After-sales service and free delivery are available.")
    assert not VineImportService._description_contains_source_noise("Useful product with verified features and specifications.")
