from types import SimpleNamespace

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
