from app.models.models import Listing, PricingResearchJob, User


def test_vine_pricing_recovery_assigns_positive_etv_without_research_or_publication(monkeypatch, db_session):
    from app.workers import tasks
    from app.services.amazon_media import AmazonProductMediaProvider
    monkeypatch.setattr(AmazonProductMediaProvider, "fetch_product_page_facts", lambda *args, **kwargs: {})

    user = User(email="vine-pricing-worker@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status="draft",
        title="Acme Model A100 cordless tool",
        quantity=1,
        listing_price=None,
        suggested_price=None,
        source_metadata={"asin": "B001234567", "estimated_tax_value": 48.0},
        marketplace_data={},
    )
    db_session.add(listing)
    db_session.commit()
    original_ask = listing.listing_price
    original_suggestion = listing.suggested_price

    async def fake_refresh(session, fresh_listing):
        market = dict(fresh_listing.marketplace_data or {})
        market["pricing_analysis"] = {
            "external_research_status": "results",
            "external_research_date": "2026-12-18T12:00:00+00:00",
            "external_active_asking_count": 4,
            "external_sold_comparable_count": 0,
            "recommendation_eligible": False,
            "unverified_estimate": {"amount": 31.5, "basis": "active asking prices only", "not_a_recommendation": True},
        }
        fresh_listing.marketplace_data = market
        session.add(fresh_listing)
        session.commit()
        return market["pricing_analysis"]

    monkeypatch.setattr(tasks, "refresh_listing_external_pricing", fake_refresh)
    first = tasks.recover_vine_pricing_task.apply(args=[user.id, 1, False]).get()
    db_session.expire_all()
    saved = db_session.get(Listing, listing.id)
    assert first["researched"] == 0
    assert first["price_repair"]["source_prices_assigned"] == 1
    assert saved.listing_price == 48.0
    assert saved.suggested_price == 48.0
    assert saved.marketplace_data["pricing_analysis"]["provenance"] == "vine_etv_fallback"
    assert db_session.query(PricingResearchJob).filter_by(listing_id=listing.id).count() == 1
    job = db_session.query(PricingResearchJob).filter_by(listing_id=listing.id).one()
    assert job.status == "AUTO_BLOCKED"

    second = tasks.recover_vine_pricing_task.apply(args=[user.id, 1, False]).get()
    assert second["selected"] == 0
    assert db_session.query(PricingResearchJob).filter_by(listing_id=listing.id).count() == 1


def test_vine_pricing_recovery_records_provider_failure_for_bounded_retry(monkeypatch, db_session):
    from app.workers import tasks

    user = User(email="vine-pricing-failure@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(user_id=user.id, source_type="amazon_vine", status="draft", title="Useful product model Z9", quantity=1)
    db_session.add(listing)
    db_session.commit()

    async def fail_refresh(_session, _listing):
        raise RuntimeError("provider returned 503")

    monkeypatch.setattr(tasks, "refresh_listing_external_pricing", fail_refresh)
    result = tasks.recover_vine_pricing_task.apply(args=[user.id, 1, False]).get()
    db_session.expire_all()
    job = db_session.query(PricingResearchJob).filter_by(listing_id=listing.id).one()
    assert result["failed"] == 1
    assert job.status == "AUTO_BLOCKED"
    assert job.attempt_count == 1
    assert "503" in job.error_detail
    assert listing.listing_price is None
    assert listing.suggested_price is None


def test_archived_ebay_vine_row_is_excluded_from_durable_price_recovery(db_session):
    from app.workers import tasks

    user = User(email="vine-pricing-archived-ebay@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    listing = Listing(
        user_id=user.id,
        source_type="amazon_vine",
        status="draft",
        title="Archived Vine price row",
        listing_price=12.0,
        quantity=1,
        custom_labels=["amazon_vine", "archived_ebay"],
        source_metadata={
            "asin": "B012345678",
            "amazon_match_asin": "B012345678",
            "amazon_match_status": "matched",
            "amazon_product_facts": {"current_price": 35.0, "price_source": "asin_product_offer_widget_v2"},
            "estimated_tax_value": 30.0,
        },
    )
    db_session.add(listing)
    db_session.commit()

    result = tasks.recover_vine_pricing_task.apply(args=[user.id, 1, False]).get()
    db_session.refresh(listing)

    assert result["amazon_refresh"]["eligible"] == 0
    assert result["active_vine"] == 0
    assert result["selected"] == 0
    assert listing.listing_price == 12.0
