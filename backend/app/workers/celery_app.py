from celery.schedules import crontab
from celery import Celery

from app.core.config import settings

celery_app = Celery("posterpro", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_track_started=True,
    # Job/application state is durable in PosterPro's database. Celery result
    # keys are ephemeral transport metadata; retaining them for the default
    # day caused the small Redis field host to grow until it was OOM-killed.
    # Keep enough history for the Jobs UI while bounding broker memory.
    result_expires=3600,
    task_serializer="json",
    accept_content=["json"],
    task_default_queue="posterpro",
    task_default_exchange="posterpro",
    task_default_routing_key="posterpro",
    task_queue_max_priority=10,
    task_default_priority=5,
    task_routes={
        # The mutable-production topology has no generic `posterpro` consumer.
        # Keep the scheduler light on the existing preflight consumer and send
        # the actual media scan/reconciliation to the bounded inventory worker.
        # This avoids silently stranding Google Photos intake on the default
        # queue while preserving one-at-a-time processing.
        "queue_due_intake_syncs": {"queue": "posterpro-preflight", "routing_key": "posterpro-preflight", "priority": 3},
        "drain_intake_provider_media": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 4},
        "process_intake_reconciliation_jobs": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 4},
        "reconcile_retroactive_intake_boundaries": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 4},
        "resume_vine_processing": {"queue": "posterpro", "routing_key": "posterpro", "priority": 1},
        # Vine report draft generation is a bounded, non-publishing workflow.
        # Keep it isolated so a stopped generic worker cannot strand uploads,
        # and so it cannot share a queue with commercial publication jobs.
        "build_vine_batch_drafts": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 7},
        "repair_recent_vine_images": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 6},
        "dispatch_vine_image_recovery_jobs": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 6},
        "submit_vine_image_recovery_request": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 6},
        "poll_vine_image_recovery_job": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 6},
        # Commercial writes use a dedicated, single-consumer queue. The
        # worker for this queue is separate from generic enrichment, polling,
        # and recovery tasks. Jobs reach it only after PosterPro's authenticated
        # operator approval route has persisted the approved payload.
        "publish_listing_to_marketplace": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        "process_marketplace_crosspost_job": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        # The durable dispatcher itself must execute on a queue with a live
        # consumer; otherwise Beat silently strands its watchdog on `posterpro`.
        "dispatch_queued_crosspost_jobs": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        "resume_product_research_backlog": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 6},
        "resume_image_identification_backlog": {"queue": "posterpro", "routing_key": "posterpro", "priority": 8},
        # The category worker unit is not installed on the current host. Keep
        # review-only taxonomy work on the active bounded inventory consumer
        # until the dedicated service is installed; never strand Beat ticks.
        "process_marketplace_taxonomy_suggestion_job": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 5},
        "resume_marketplace_category_suggestion_jobs": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 5},
        # Inventory enrichment has a dedicated consumer.  Marketplace sync
        # and publication traffic must not starve the autonomous listing
        # pipeline or make its progress depend on an operator session.
        "resume_incomplete_listings": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 8},
        "research_google_intake_pricing": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 6},
        "recover_vine_pricing": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 6},
        "reevaluate_legacy_recovery_attention": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 7},
        "refresh_listing_marketplace_preflight": {"queue": "posterpro-preflight", "routing_key": "posterpro-preflight", "priority": 8},
        # These Beat-driven recovery/watchdog tasks used to fall through to
        # the generic queue.  That consumer was retired during the specialized
        # worker migration, so Beat accumulated duplicate global ticks there.
        # Route each task to the bounded worker that owns its durable state.
        "resume_waiting_ai_work": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 6},
        "resume_vine_processing": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 6},
        "dispatch_pending_hosted_bridge_polls": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 1},
        "repair_blocked_facebook_publish_targets": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        "repair_google_listing_categories": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 6},
        "sweep_legacy_listing_preflights": {"queue": "posterpro-preflight", "routing_key": "posterpro-preflight", "priority": 7},
        "resume_image_identification_backlog": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 6},
        "repair_vine_listing_quality": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 6},
        "reconcile_vine_review_handoffs": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 7},
        "audit_published_vine_quality": {"queue": "posterpro-vine", "routing_key": "posterpro-vine", "priority": 5},
        "sync_ebay_active_listings": {"queue": "posterpro-preflight", "routing_key": "posterpro-preflight", "priority": 5},
        "poll_for_sales": {"queue": "posterpro-preflight", "routing_key": "posterpro-preflight", "priority": 5},
        "process_incoming_offers": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        "send_personalized_offers": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        "monitor_and_relist": {"queue": "posterpro-publish", "routing_key": "posterpro-publish", "priority": 0},
        "process_overnight_storage_batches": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 4},
        "flag_stale_listings": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 4},
        "adjust_active_listing_prices": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 4},
        "purge_expired_sold_media": {"queue": "posterpro-inventory", "routing_key": "posterpro-inventory", "priority": 2},
        "*": {"queue": "posterpro", "routing_key": "posterpro"},
    },
    imports=("app.workers.tasks",),
    beat_schedule={
        "sweep-prepared-vine-preflights-every-5m": {
            "task": "sweep_legacy_listing_preflights",
            "schedule": crontab(minute="*/5"),
            "kwargs": {"batch_size": 25},
        },
        "reconcile-vine-review-handoffs-every-5m": {
            "task": "reconcile_vine_review_handoffs",
            "schedule": crontab(minute="*/5"),
            "kwargs": {"batch_size": 200},
        },
        "adjust-active-listing-prices-every-24h": {
            "task": "adjust_active_listing_prices",
            "schedule": crontab(minute=0, hour=0),
        },
        "monitor-and-relist-nightly": {
            "task": "monitor_and_relist",
            "schedule": crontab(minute=15, hour=1),
        },
        "process-ebay-incoming-offers-every-15m": {
            "task": "process_incoming_offers",
            "schedule": crontab(minute="*/15"),
        },
        "send-personalized-offers-every-20m": {
            "task": "send_personalized_offers",
            "schedule": crontab(minute="*/20"),
        },
        "run-overnight-storage-batches": {
            "task": "process_overnight_storage_batches",
            "schedule": crontab(minute=30, hour=2),
        },
        "poll-for-sales-every-15m": {
            "task": "poll_for_sales",
            "schedule": crontab(minute="*/15"),
        },
        "purge-expired-sold-media-hourly": {
            "task": "purge_expired_sold_media",
            "schedule": crontab(minute=10),
        },
        # Keep the local Published/Archived projection aligned with the
        # account's actual active eBay set.  The sync is read-only remotely and
        # archives only identities absent from a complete successful snapshot.
        "sync-ebay-active-listings-every-15m": {
            "task": "sync_ebay_active_listings",
            "schedule": crontab(minute="*/15"),
        },
        "flag-stale-listings-daily": {
            "task": "flag_stale_listings",
            "schedule": crontab(minute=5, hour=0),
        },
        "recover-intake-reconciliation-jobs-every-minute": {
            "task": "process_intake_reconciliation_jobs",
            "schedule": crontab(minute="*"),
        },
        "dispatch-durable-crosspost-jobs-every-minute": {
            "task": "dispatch_queued_crosspost_jobs",
            "schedule": crontab(minute="*"),
        },
        "recover-hosted-marketplace-polls-every-minute": {
            "task": "dispatch_pending_hosted_bridge_polls",
            "schedule": crontab(minute="*"),
            "args": [50],
        },
        "repair-deterministic-facebook-publish-blocks-every-minute": {
            "task": "repair_blocked_facebook_publish_targets",
            "schedule": crontab(minute="*"),
            "args": [25],
        },
        "queue-due-intake-syncs-every-5m": {
            "task": "queue_due_intake_syncs",
            "schedule": crontab(minute="*/5"),
        },
        # Local timeline repairs can be authoritative even when a rendered
        # slate could not be inserted upstream.  Reconcile them through the
        # durable intake service, then hand resulting drafts to inventory.
        "reconcile-retroactive-intake-boundaries-every-minute": {
            "task": "reconcile_retroactive_intake_boundaries",
            "schedule": crontab(minute="*"),
        },
        "repair-recent-vine-images-every-5m": {
            "task": "repair_recent_vine_images",
            "schedule": crontab(minute="*/5"),
        },
        "dispatch-vine-image-recovery-every-minute": {
            "task": "dispatch_vine_image_recovery_jobs",
            "schedule": crontab(minute="*"),
            "args": [3],
        },
        "repair-vine-listing-quality-every-15m": {
            "task": "repair_vine_listing_quality",
            "schedule": crontab(minute="*/15"),
        },
        "resume-vine-processing-every-minute": {
            "task": "resume_vine_processing",
            "schedule": crontab(minute="*"),
            "args": [None, 25, False],
        },
        "audit-published-vine-quality-hourly": {
            "task": "audit_published_vine_quality",
            "schedule": crontab(minute=25),
        },
        "resume-waiting-ai-work-every-minute": {
            "task": "resume_waiting_ai_work",
            "schedule": crontab(minute="*"),
        },
        # Keep the single inventory worker responsive. A previous schedule
        # ran a broad catalog pass every 5m plus intake and recovery passes;
        # each pass summarized all 2k+ listings and saturated the worker with
        # 60+ expensive scans/hour. Vine has its own queue; process Google
        # slate drafts in a small, bounded pass instead.
        "resume-google-intake-every-5m": {
            "task": "resume_incomplete_listings",
            "schedule": crontab(minute="*/5"),
            "args": [None, 2, False, ["intake_head_slate"]],
        },
        # Adds real external asking-comparable provenance to a small number of
        # unreviewed Google timeline drafts. It never changes a listing price
        # or promotes a draft; those decisions remain behind quality review.
        "research-google-intake-pricing-every-15m": {
            "task": "research_google_intake_pricing",
            "schedule": crontab(minute="*/15"),
            "args": [5, False],
        },
        # Vine pricing recovery refreshes bounded exact-ASIN offers and applies
        # positive ETV fallback; manual overrides and publication approval stay
        # protected. True missing-source gaps receive separate research.
        "recover-vine-pricing-every-15m": {
            "task": "recover_vine_pricing",
            "schedule": crontab(minute="*/15"),
            "args": [None, 5, False],
        },
        # Recovered Google-photo inventory is a separate durable intake lane.
        # It must not depend on a browser session or on a human invoking the
        # generic backfill endpoint.  The processing service atomically leases
        # one listing at a time and applies recovery-group ordering.
        "resume-google-recovery-processing-every-15m": {
            "task": "resume_incomplete_listings",
            "schedule": crontab(minute="*/15"),
            "args": [None, 1, False, ["media_inventory_recovery"]],
        },
        # Capability upgrades must be able to reopen historical Attention
        # rows without a Codex/manual database loop.  The task marks true
        # human blockers with a versioned verdict and processes at most one
        # newly machine-resolvable recovery listing per tick.
        "reevaluate-legacy-recovery-attention-every-5m": {
            "task": "reevaluate_legacy_recovery_attention",
            "schedule": crontab(minute="*/5"),
            "args": [None, 1, False],
        },
        "repair-google-taxonomy-every-5m": {
            "task": "repair_google_listing_categories",
            "schedule": crontab(minute="*/5"),
            "args": [None, 10],
        },
        "resume-image-identification-every-10m": {
            "task": "resume_image_identification_backlog",
            "schedule": crontab(minute="*/10"),
            "args": [None, 3, False],
        },
        "resume-product-research-every-15m": {
            "task": "resume_product_research_backlog",
            "schedule": crontab(minute="*/15"),
            "args": [None, 4, False],
        },
        # Historical cleanup jobs stay available for manual use but are not
        # self-requeued by default on the 2 GB field host.
    },
)
