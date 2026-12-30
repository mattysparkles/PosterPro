from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from app.models.enums import ListingStatus
from app.models.models import Listing, User
from app.services.archive_policy import archive_exclusion_clause, listing_is_active_sellable, listing_is_archived


def test_shared_archive_policy_covers_every_archive_label_and_uncertain_archive_state():
    for label in ("archived_vine", "archived_sold", "archived_ebay"):
        row = SimpleNamespace(status=ListingStatus.draft, custom_labels=[label], marketplace_data={})
        assert listing_is_archived(row)
        assert not listing_is_active_sellable(row)
    for state in ("archived", "unpublished", "remote_state_unknown", "partially_unpublished", "unpublishing", "archive_failed"):
        row = SimpleNamespace(status=ListingStatus.draft, custom_labels=[], marketplace_data={"archive_state": {"status": state}})
        assert listing_is_archived(row)
        assert not listing_is_active_sellable(row)


def test_shared_sql_archive_filter_excludes_all_labels_and_archive_states(db_session):
    user = User(email=f"archive-policy-{uuid4()}@example.com", role="owner", is_admin=True)
    db_session.add(user)
    db_session.flush()
    rows = [
        Listing(user_id=user.id, status=ListingStatus.draft, title=f"archive label {label}", custom_labels=[label], marketplace_data={})
        for label in ("archived_vine", "archived_sold", "archived_ebay")
    ]
    rows += [
        Listing(user_id=user.id, status=ListingStatus.draft, title=f"archive state {state}", custom_labels=[], marketplace_data={"archive_state": {"status": state}})
        for state in ("archived", "unpublished", "remote_state_unknown", "partially_unpublished", "unpublishing", "archive_failed")
    ]
    active = Listing(user_id=user.id, status=ListingStatus.draft, title="active row", custom_labels=[], marketplace_data={})
    db_session.add_all([*rows, active])
    db_session.commit()

    ids = set(db_session.scalars(select(Listing.id).where(Listing.user_id == user.id, archive_exclusion_clause(Listing))).all())
    assert ids == {active.id}
