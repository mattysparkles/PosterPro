from app.workers.celery_app import celery_app


def test_commercial_publish_tasks_use_the_scoped_approval_queue():
    routes = celery_app.conf.task_routes
    for task_name in (
        "publish_listing_to_marketplace",
        "process_marketplace_crosspost_job",
    ):
        route = routes[task_name]
        assert route["queue"] == "posterpro-publish"
        assert route["routing_key"] == "posterpro-publish"
        assert route["priority"] == 0


def test_generic_work_stays_off_the_scoped_publish_queue():
    routes = celery_app.conf.task_routes
    assert routes["resume_incomplete_listings"]["queue"] == "posterpro-inventory"
    assert routes["*"]["queue"] == "posterpro"


def test_intake_tasks_route_to_consumed_queues_not_unserved_default():
    routes = celery_app.conf.task_routes
    assert routes["queue_due_intake_syncs"]["queue"] == "posterpro-preflight"
    for task_name in (
        "drain_intake_provider_media",
        "process_intake_reconciliation_jobs",
        "reconcile_retroactive_intake_boundaries",
    ):
        assert routes[task_name]["queue"] == "posterpro-inventory"


def test_beat_recovery_tasks_do_not_accumulate_on_unserved_default_queue():
    routes = celery_app.conf.task_routes
    expected = {
        "resume_waiting_ai_work": "posterpro-inventory",
        "resume_vine_processing": "posterpro-vine",
        "dispatch_pending_hosted_bridge_polls": "posterpro-publish",
        "repair_blocked_facebook_publish_targets": "posterpro-publish",
        "repair_google_listing_categories": "posterpro-inventory",
        "sweep_legacy_listing_preflights": "posterpro-preflight",
        "resume_image_identification_backlog": "posterpro-inventory",
        "resume_product_research_backlog": "posterpro-inventory",
        "repair_vine_listing_quality": "posterpro-vine",
        "audit_published_vine_quality": "posterpro-vine",
        "sync_ebay_active_listings": "posterpro-preflight",
        "poll_for_sales": "posterpro-preflight",
        "process_incoming_offers": "posterpro-publish",
        "send_personalized_offers": "posterpro-publish",
        "monitor_and_relist": "posterpro-publish",
        "process_overnight_storage_batches": "posterpro-inventory",
        "flag_stale_listings": "posterpro-inventory",
        "adjust_active_listing_prices": "posterpro-inventory",
        "purge_expired_sold_media": "posterpro-inventory",
    }
    for task_name, queue in expected.items():
        assert routes[task_name]["queue"] == queue, task_name
        assert routes[task_name]["routing_key"] == queue, task_name


def test_every_scheduled_task_routes_to_a_consumed_specialized_queue():
    from app.workers.publish_dispatcher import celery_app as dispatcher_app

    routes = celery_app.conf.task_routes
    for app in (celery_app, dispatcher_app):
        for schedule_name, entry in app.conf.beat_schedule.items():
            task_name = entry["task"]
            route = routes.get(task_name, routes.get("*", {}))
            assert route.get("queue") != "posterpro", (schedule_name, task_name)


def test_inventory_beat_schedule_uses_bounded_nonoverlapping_google_passes():
    schedule = celery_app.conf.beat_schedule
    from app.workers.celery_app import celery_app as task_worker_app
    from app.workers.publish_dispatcher import celery_app as dispatcher_app

    # Importing the isolated dispatcher must not replace the task worker's
    # inventory/google intake schedule.
    assert "recover-intake-reconciliation-jobs-every-minute" in task_worker_app.conf.beat_schedule
    assert "recover-publisher-delivery-every-30-seconds" in dispatcher_app.conf.beat_schedule
    inventory_passes = {
        key: entry for key, entry in schedule.items()
        if entry.get("task") == "resume_incomplete_listings"
    }
    assert set(inventory_passes) == {
        "resume-google-intake-every-5m",
        "resume-google-recovery-processing-every-15m",
    }
    assert inventory_passes["resume-google-intake-every-5m"]["args"][1] == 2
    assert inventory_passes["resume-google-recovery-processing-every-15m"]["args"][1] == 1
