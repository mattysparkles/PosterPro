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
