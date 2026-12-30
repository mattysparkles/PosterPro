from types import SimpleNamespace
from datetime import UTC, datetime, timedelta

from app.models.enums import ListingStatus
from app.models.models import Listing, User
from app.services import preflight_queue
from app.workers import tasks


def test_preflight_sweep_queues_each_enabled_destination_on_isolated_preflight_worker(db_session, monkeypatch):
    user = User(email="preflight-sweep@example.com")
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        status=ListingStatus.draft,
        source_type="amazon_vine",
        processing_state="processed",
        title="Acme compact travel lantern model L40",
        description="Compact travel lantern, model L40, with verified product details and included components.",
        listing_price=29.99,
        quantity=1,
        custom_labels=[],
        marketplace_data={"targets": ["ebay", "facebook"]},
    )
    db_session.add(listing)
    db_session.commit()

    dispatched = []
    monkeypatch.setattr(
        tasks,
        "refresh_listing_marketplace_preflight_task",
        SimpleNamespace(apply_async=lambda *args, **kwargs: dispatched.append((args, kwargs))),
    )

    result = tasks.sweep_legacy_listing_preflights_task(batch_size=10)

    assert result["scanned"] == 1
    assert result["queued"] == 2
    assert {call[1]["args"][1] for call in dispatched} == {"ebay", "facebook"}
    assert all(call[1]["queue"] == "posterpro-preflight" for call in dispatched)
    assert tasks.celery_app.conf.task_routes["refresh_listing_marketplace_preflight"]["queue"] == "posterpro-preflight"


def test_preflight_sweep_deduplicates_unchanged_current_preflight(db_session, monkeypatch):
    user = User(email="preflight-sweep-dedupe@example.com")
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        status=ListingStatus.draft,
        source_type="amazon_vine",
        processing_state="processed",
        title="Acme compact travel lantern model L40",
        description="Compact travel lantern, model L40, with verified product details and included components.",
        listing_price=29.99,
        quantity=1,
        custom_labels=[],
        marketplace_data={"targets": ["ebay"]},
    )
    db_session.add(listing)
    db_session.commit()
    fingerprint = preflight_queue.publication_payload_hash(listing, "ebay")
    listing.marketplace_data = {
        "targets": ["ebay"],
        "marketplace_preflight": {"by_marketplace": {"ebay": {
            "execution_payload_hash": fingerprint,
            "last_checked_at": __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat(),
        }}},
    }
    db_session.commit()

    dispatched = []
    monkeypatch.setattr(
        tasks,
        "refresh_listing_marketplace_preflight_task",
        SimpleNamespace(apply_async=lambda *args, **kwargs: dispatched.append((args, kwargs))),
    )
    result = tasks.sweep_legacy_listing_preflights_task(batch_size=10)
    assert result["queued"] == 0
    assert dispatched == []


def test_successful_exact_payload_preflight_is_not_rescheduled_after_ttl(db_session, monkeypatch):
    user = User(email="preflight-success-persistent@example.com")
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id, status=ListingStatus.draft, source_type="amazon_vine",
        processing_state="processed", title="Acme compact travel lantern model L40",
        description="Compact travel lantern, model L40, with verified product details and included components.",
        listing_price=29.99, quantity=1, custom_labels=[], marketplace_data={"targets":["ebay"]},
    )
    db_session.add(listing)
    db_session.commit()
    fingerprint = preflight_queue.publication_payload_hash(listing, "ebay")
    listing.marketplace_data = {"targets":["ebay"], "marketplace_preflight":{"by_marketplace":{"ebay":{
        "execution_payload_hash":fingerprint,
        "last_checked_at":(datetime.now(UTC) - timedelta(days=4)).isoformat(),
        "status":"ready_with_warnings", "preparation_status":"ready_with_warnings",
        "blockers":[], "preparation_blockers":[],
    }}}}
    db_session.commit()
    dispatched = []
    monkeypatch.setattr(tasks, "refresh_listing_marketplace_preflight_task", SimpleNamespace(apply_async=lambda *args, **kwargs: dispatched.append((args, kwargs))))

    result = preflight_queue.queue_listing_marketplace_preflight(listing.id, "ebay", reason="scheduled_sweep")

    assert result["status"] == "already_current"
    assert dispatched == []


def test_second_edit_replaces_pending_preflight_fingerprint(db_session, monkeypatch):
    user = User(email="preflight-latest-edit-only@example.com")
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id, status=ListingStatus.draft, source_type="amazon_vine",
        processing_state="processed", title="Acme compact travel lantern model L40",
        description="Compact travel lantern, model L40, with verified product details and included components.",
        listing_price=29.99, quantity=1, custom_labels=[], marketplace_data={"targets":["ebay"]},
    )
    db_session.add(listing)
    db_session.commit()
    dispatched = []
    monkeypatch.setattr(tasks, "refresh_listing_marketplace_preflight_task", SimpleNamespace(apply_async=lambda *args, **kwargs: dispatched.append((args, kwargs))))

    listing.title = "Acme compact travel lantern model L41"
    db_session.commit()
    first = preflight_queue.queue_listing_marketplace_preflight(listing.id, "ebay", reason="first_edit")
    db_session.expire_all()
    listing = db_session.get(Listing, listing.id)
    listing.title = "Acme compact travel lantern model L42"
    db_session.commit()
    second = preflight_queue.queue_listing_marketplace_preflight(listing.id, "ebay", reason="second_edit")

    db_session.expire_all()
    saved = db_session.get(Listing, listing.id)
    job = saved.marketplace_data["marketplace_preflight_jobs"]["by_marketplace"]["ebay"]
    latest_fingerprint = preflight_queue.publication_payload_hash(saved, "ebay")
    assert first["queued"] is True and second["queued"] is True
    assert len(dispatched) == 2
    assert job["fingerprint"] == latest_fingerprint
    assert dispatched[-1][1]["task_id"].endswith(latest_fingerprint[:24])


def test_legacy_queued_preflight_is_redelivered_to_isolated_queue(db_session, monkeypatch):
    user = User(email="preflight-legacy-queue@example.com")
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        status=ListingStatus.draft,
        source_type="amazon_vine",
        processing_state="processed",
        title="Acme compact travel lantern model L40",
        description="Compact travel lantern, model L40, with verified product details and included components.",
        listing_price=29.99,
        quantity=1,
        custom_labels=[],
        marketplace_data={
            "targets": ["ebay"],
            "marketplace_preflight_jobs": {"by_marketplace": {"ebay": {
                "status": "queued", "fingerprint": "legacy-fingerprint",
            }}},
        },
    )
    db_session.add(listing)
    db_session.commit()
    fingerprint = preflight_queue.publication_payload_hash(listing, "ebay")
    listing.marketplace_data["marketplace_preflight_jobs"]["by_marketplace"]["ebay"]["fingerprint"] = fingerprint
    db_session.commit()
    dispatched = []
    monkeypatch.setattr(
        tasks,
        "refresh_listing_marketplace_preflight_task",
        SimpleNamespace(apply_async=lambda *args, **kwargs: dispatched.append((args, kwargs))),
    )

    result = preflight_queue.queue_listing_marketplace_preflight(
        listing.id, "ebay", reason="queue_migration_recovery",
    )

    assert result["queued"] is True
    assert dispatched[0][1]["queue"] == "posterpro-preflight"
    assert dispatched[0][1]["task_id"] == f"preflight-{listing.id}-ebay-{fingerprint[:24]}"


def test_completed_preflight_keeps_reviewable_draft_in_approval_queue_when_publish_is_blocked(db_session, monkeypatch):
    user = User(email="preflight-review-vs-publish@example.com")
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        status=ListingStatus.draft,
        source_type="amazon_vine",
        processing_state="queued",
        title="Acme compact travel lantern model L40",
        description="Compact travel lantern with the correct model and included parts.",
        listing_price=29.99,
        quantity=1,
        custom_labels=[],
        marketplace_data={
            "targets": ["ebay"],
            "marketplace_preflight_jobs": {"by_marketplace": {"ebay": {
                "status": "queued", "fingerprint": "test-fingerprint", "attempts": 0,
            }}},
        },
    )
    db_session.add(listing)
    db_session.commit()

    class PreflightService:
        def preflight_listing(self, db, row, marketplace, *, allow_live_metadata_refresh):  # noqa: ARG002
            return {
                "marketplace": marketplace,
                "status": "blocked",
                "blockers": [{"code": "EBAY_IMAGES_MISSING", "message": "Destination image authorization is missing."}],
                "warnings": [],
            }

        def cache_preflight_summary(self, db, row, preflight):  # noqa: ARG002
            return preflight

    monkeypatch.setattr(tasks, "MarketplacePreflightService", PreflightService)
    monkeypatch.setattr(tasks, "publication_payload_hash", lambda row, marketplace: "test-fingerprint")
    monkeypatch.setattr(tasks, "canonical_listing_readiness", lambda row, marketplace=None: {
        "queue": "NEEDS_REVIEW",
        "publishable": False,
        "destination_preflight_pending": False,
        "blocking_reasons": [],
    })

    result = tasks.refresh_listing_marketplace_preflight_task.run(
        listing.id, "ebay", "test-fingerprint", reason="regression_test",
    )

    db_session.expire_all()
    saved = db_session.get(Listing, listing.id)
    assert result["status"] == "completed"
    assert result["publishable"] is False
    assert result["queue"] == "NEEDS_REVIEW"
    assert saved.needs_review is True
    assert saved.processing_state == "complete"
    assert str(saved.status.value if hasattr(saved.status, "value") else saved.status).lower() == "draft"
    job = saved.marketplace_data["marketplace_preflight_jobs"]["by_marketplace"]["ebay"]
    assert job["publishable"] is False
    assert job["blockers"][0]["code"] == "EBAY_IMAGES_MISSING"
