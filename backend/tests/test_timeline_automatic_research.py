from datetime import datetime, UTC, timedelta
from types import SimpleNamespace

from app.models.models import Listing, User, PricingResearchJob, PricingResearchSession, PricingResearchComparable, ListingRevision
from app.models.enums import ListingStatus
from app.services import external_pricing_research as service


def listing_row(db, **kwargs):
    user = User(email=f'research-{id(kwargs)}@example.test')
    db.add(user); db.flush()
    row = Listing(user_id=user.id, title='Acme Widget Model AB123', source_type='intake_head_slate',
        status=ListingStatus.PROCESSED, needs_review=True, item_specifics={'Brand': 'Acme', 'Model': 'AB123'},
        listing_price=19, **kwargs)
    db.add(row); db.commit()
    return row


def test_all_review_states_and_sources_are_scheduled_once_without_starvation(db_session, monkeypatch):
    row = listing_row(db_session)
    other = Listing(user_id=row.user_id, title='Recovered item', source_type='media_inventory_recovery', status=ListingStatus.draft)
    excluded = Listing(user_id=row.user_id, title='Archived', source_type='intake_head_slate', status=ListingStatus.archived)
    db_session.add_all([other, excluded]); db_session.commit()
    selected = service.resume_timeline_research(db_session, limit=5, dry_run=True)
    assert set(selected['listing_ids']) == {row.id, other.id}
    db_session.add(PricingResearchJob(user_id=row.user_id, listing_id=row.id, status='TIMELINE_COMPLETE'))
    db_session.commit()
    assert service.resume_timeline_research(db_session, limit=1, dry_run=True)['listing_ids'] == [other.id]


def test_browser_sold_proof_rejects_best_offer_old_and_undated_cards(db_session):
    row = listing_row(db_session)
    session = PricingResearchSession(user_id=row.user_id, listing_id=row.id, search_query='AB123', search_url='https://www.ebay.com/sch/i.html')
    db_session.add(session); db_session.flush()
    today = datetime.now(UTC).strftime('%b %d, %Y')
    base = dict(title=row.title, price=45, shipping_price=0, currency='USD', condition='Used', sold_date_text=today,
        source_url='https://www.ebay.com/itm/123456789012', page_status_evidence='UNVERIFIED')
    cards = [{**base, 'source_record_id': '1'}, {**base, 'source_record_id': '2', 'attestation_block_reason': 'Best Offer'},
        {**base, 'source_record_id': '3', 'sold_date_text': 'Jan 01, 2020'}, {**base, 'source_record_id': '4', 'sold_date_text': None}]
    pages = [{'source': 'ebay_sold', 'status': 'observed', 'captured_at': today, 'capture': {'comparables': cards}}]
    assert service.persist_browser_sold_evidence(db_session, row, session, pages) == 1
    assert [x.verification_status for x in db_session.query(PricingResearchComparable).order_by(PricingResearchComparable.id)] == ['VERIFIED_SOLD', 'UNVERIFIED', 'UNVERIFIED', 'UNVERIFIED']


def test_price_changes_require_identity_sold_evidence_and_preserve_manual(db_session, monkeypatch):
    row = listing_row(db_session, source_metadata={'automatic_product_review': {'version': service.TIMELINE_RESEARCH_VERSION}})
    async def pages(*args, **kwargs): return []
    async def refresh(*args, **kwargs): return {'recommendation_eligible': True, 'provenance': 'sold_comps', 'recommended_price': 45, 'verified_sold_comp_count': 3}
    monkeypatch.setattr(service, 'collect_research_pages', pages)
    monkeypatch.setattr(service, 'refresh_listing_external_pricing', refresh)
    monkeypatch.setattr(service, 'timeline_photo_paths', lambda _: [])
    job = PricingResearchJob(user_id=row.user_id, listing_id=row.id, status='TIMELINE_RUNNING')
    db_session.add(job); db_session.commit()
    result = service.run_timeline_research(db_session, row, job)
    assert result['status'] == 'TIMELINE_COMPLETE'
    assert row.listing_price == 45
    assert db_session.query(ListingRevision).one().changed_fields['listing_price']['before'] == 19
    row.marketplace_data = {'manual_price_override': 33}
    row.listing_price = 33
    db_session.commit()
    service.run_timeline_research(db_session, row, job)
    assert row.listing_price == 33
    row.marketplace_data = {}; row.status = ListingStatus.PUBLISHED; row.listing_price = 29
    db_session.commit()
    service.run_timeline_research(db_session, row, job)
    assert row.listing_price == 29


def test_unknown_identity_never_applies_price(db_session, monkeypatch):
    row = listing_row(db_session)
    async def pages(*args, **kwargs): return []
    async def refresh(*args, **kwargs): return {'recommendation_eligible': True, 'provenance': 'sold_comps', 'recommended_price': 45, 'verified_sold_comp_count': 3}
    monkeypatch.setattr(service, 'collect_research_pages', pages)
    monkeypatch.setattr(service, 'refresh_listing_external_pricing', refresh)
    monkeypatch.setattr(service, 'timeline_photo_paths', lambda _: [])
    job = PricingResearchJob(user_id=row.user_id, listing_id=row.id, status='TIMELINE_RUNNING')
    db_session.add(job); db_session.commit()
    result = service.run_timeline_research(db_session, row, job)
    assert result['status'] == 'TIMELINE_WAITING'
    assert row.listing_price == 19


def test_generated_searches_have_sold_filters_and_retail_sources():
    row = SimpleNamespace(title='Acme Widget', item_specifics={'Brand': 'Acme', 'Model': '123'}, source_metadata={})
    searches = service.research_searches(row)
    assert {x['source'] for x in searches} == {'ebay_sold', 'google_shopping', 'marketplace_retail'}
    assert all('LH_Sold=1' in x['url'] and 'LH_Complete=1' in x['url'] for x in searches if x['source'] == 'ebay_sold')


def test_group_description_survives_batch_merge(tmp_path, monkeypatch):
    from app.services.photo_enrichment import PhotoEnrichmentService
    path = tmp_path / 'photo.jpg'; path.write_bytes(b'x')
    instance = PhotoEnrichmentService()
    monkeypatch.setattr(instance, '_group_evidence_vision_batch', lambda *a, **kw: {
        'identity': {'brand': 'Acme', 'model': 'AB123'}, 'description': 'Visible blue metal widget.', 'confidence': .9})
    result = instance._group_evidence_vision([str(path)], db=object(), user_id=1, lineage={})
    assert result['description'] == 'Visible blue metal widget.'


def test_current_ebay_cards_preserve_sold_date_and_shipping():
    from app.services.ebay_operator_capture import parse_operator_clipboard
    result = parse_operator_clipboard('<li class="s-card"><a href="https://www.ebay.com/itm/123456789012"><span class="s-card__title">Acme AB123 Widget</span></a><span>Sold Jan 1, 2027</span><span>Used</span><span>$42.00</span><span>Free shipping</span></li>', '', 'https://www.ebay.com/sch/i.html?LH_Sold=1&LH_Complete=1')
    row = result['comparables'][0]
    assert row['title'] == 'Acme AB123 Widget'
    assert row['sold_date_text'] == 'Jan 1, 2027'
    assert row['shipping_price'] == 0
