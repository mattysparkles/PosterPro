"""Shared, read-only external pricing research persistence.

This service records provider evidence and an analysis only. It never changes a
listing's customer-facing price or readiness state.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models.models import Listing
from app.services.ebay_comparable_research import search_ebay_active_comparables
from app.services.pricing_intelligence_service import PricingIntelligenceService


async def refresh_listing_external_pricing(db: Session, listing: Listing) -> dict[str, Any]:
    research = await search_ebay_active_comparables(listing)
    analysis = PricingIntelligenceService().recommend_price(
        db, int(listing.id), external_comparables=research.get("comparables") or [],
        # Legacy Vine amounts may be ETV or Amazon retail values. They remain
        # evidence references and must not influence a resale recommendation
        # unless the Vine importer or operator proved them as an asking price.
        ignore_unproven_listing_price=True,
    )
    listing = db.get(Listing, listing.id) or listing
    marketplace_data = dict(listing.marketplace_data or {})
    saved = dict(marketplace_data.get("pricing_analysis") or analysis)
    saved.update({
        "external_research_status": research.get("status"),
        "external_research_source": research.get("source"),
        "external_research_query": research.get("query"),
        "external_research_date": research.get("researched_at"),
        "external_active_asking_count": research.get("active_asking_count", 0),
        "external_sold_comparable_count": research.get("sold_comparable_count", 0),
        "external_research_warning": research.get("message"),
    })
    marketplace_data["pricing_analysis"] = saved
    listing.marketplace_data = marketplace_data
    db.add(listing)
    db.commit()
    return saved


# The scheduled timeline lane uses the same jobs, sessions, evidence store and
# scoring service as operator research. No second catalog or pricing engine.
TIMELINE_SOURCES = ("intake_head_slate", "google_photos_album", "media_inventory_recovery")
TIMELINE_RESEARCH_VERSION = "timeline-research-v1"


def research_searches(listing):
    from urllib.parse import urlencode
    from app.services.ebay_comparable_research import _identity_query
    query, gtin = _identity_query(listing)
    queries = list(dict.fromkeys(value for value in (gtin, query, str(listing.title or "")[:120] if query else None) if value))
    return [{"source": source, "query": value, "url": base + urlencode(params)}
        for value in queries[:2]
        for source, base, params in (
            ("ebay_sold", "https://www.ebay.com/sch/i.html?", {"_nkw": value, "LH_Sold": "1", "LH_Complete": "1", "_sop": "13"}),
            ("google_shopping", "https://www.google.com/search?", {"q": value, "tbm": "shop"}),
            ("marketplace_retail", "https://www.google.com/search?", {"q": value + " price site:walmart.com OR site:target.com OR site:mercari.com"}),
        )]


async def collect_research_pages(searches, *, photo_path=None):
    """Read public results in an isolated browser; never submit a listing.

    Challenges and sign-in walls are reported, never bypassed. Search snippets
    are retained as leads; only separately parsed sold cards can be price proof.
    """
    from playwright.async_api import async_playwright
    from datetime import datetime, UTC
    import hashlib
    output = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 900})
            page.set_default_timeout(15000)
            targets = ([{"source": "google_lens", "query": "image", "url": "https://www.google.com/imghp?hl=en"}] if photo_path else []) + searches
            for target in targets:
                observation = {**target, "captured_at": datetime.now(UTC).isoformat()}
                try:
                    response = await page.goto(target["url"], wait_until="domcontentloaded", timeout=25000)
                    if response and response.status >= 400:
                        raise RuntimeError(f"HTTP {response.status}")
                    if target["source"] == "google_lens":
                        await page.locator('[aria-label="Search by image"]').first.click()
                        await page.locator('input[type=file]').first.set_input_files(photo_path)
                        await page.wait_for_timeout(2500)
                    else:
                        await page.wait_for_timeout(750)
                    body = (await page.locator("body").inner_text())[:20000]
                    if any(term in body.casefold() for term in ("verify you are human", "unusual traffic", "pardon our interruption", "checking your browser", "before you continue to google")):
                        raise RuntimeError("provider_challenge_or_consent_required")
                    observation.update(status="observed", final_url=page.url, text=body[:7000],
                        content_sha256=hashlib.sha256(body.encode()).hexdigest())
                    if target["source"] == "google_shopping":
                        observation["retail_references"] = await page.locator(".sh-dgr__grid-result, .sh-dlr__list-result").evaluate_all(
                            "nodes => nodes.slice(0, 20).map(n => ({text: n.innerText.slice(0,1500), url: n.querySelector('a[href]')?.href || null}))")
                    if target["source"] == "ebay_sold":
                        from app.services.ebay_operator_capture import parse_operator_clipboard
                        # Capture bounded individual result cards, not arbitrary
                        # page scripts, recommendations or sponsored summaries.
                        cards = await page.locator("li.s-item, li.s-card").evaluate_all("nodes => nodes.slice(0, 60).map(n => n.outerHTML).join('')")
                        observation["capture"] = parse_operator_clipboard(cards, "", page.url)
                except Exception as exc:
                    observation.update(status="blocked", error=str(exc)[:300])
                output.append(observation)
        finally:
            await browser.close()
    return output


def persist_browser_sold_evidence(db, listing, session, pages):
    from datetime import datetime, UTC, timedelta
    from app.models.models import PricingResearchComparable
    now = datetime.now(UTC).replace(tzinfo=None)
    seen = set()
    count = 0
    for page in pages:
        if page.get("source") != "ebay_sold" or page.get("status") != "observed":
            continue
        for row in (page.get("capture") or {}).get("comparables", []):
            record_id = row["source_record_id"]
            if record_id in seen:
                continue
            seen.add(record_id)
            sold_at = None
            for fmt in ("%b %d %Y", "%B %d %Y", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"):
                try:
                    sold_at = datetime.strptime(str(row.get("sold_date_text") or "").replace(",", ""), fmt)
                    break
                except ValueError:
                    pass
            verified = bool(sold_at and now - timedelta(days=90) <= sold_at <= now
                and not row.get("attestation_block_reason") and row.get("page_status_evidence") != "COMPLETED_UNSOLD")
            db.add(PricingResearchComparable(session_id=session.id, listing_id=listing.id,
                source_record_id=record_id, title=row["title"], price=row["price"],
                shipping_price=row.get("shipping_price"), currency=row["currency"], condition=row.get("condition"),
                sold_date=sold_at, source_url=row["source_url"], product_identifiers={},
                evidence_type="SERVER_BROWSER_CAPTURE", verification_status="VERIFIED_SOLD" if verified else "UNVERIFIED",
                match_confidence=0, match_reason="Pending independent identity, condition and shipping scoring",
                evidence_provenance={"capture_page_url": page.get("final_url"), "captured_at": page["captured_at"],
                    "content_sha256": page.get("content_sha256"), "capture_hash": page["capture"].get("capture_hash"),
                    "display_text_hash": row.get("display_text_hash"), "display_text": row.get("display_text"), "sold_date_text": row.get("sold_date_text"),
                    "block_reason": row.get("attestation_block_reason"), "collector": TIMELINE_RESEARCH_VERSION}))
            count += int(verified)
    db.flush()
    return count


def timeline_photo_paths(listing):
    from app.services.listing_processing import _resolve_local_media_path
    from pathlib import Path
    from urllib.parse import urlsplit
    paths = []
    for value in [*(listing.image_urls or []), listing.raw_photo_path]:
        if isinstance(value, str) and value:
            if value.startswith(("http://", "https://")):
                value = urlsplit(value).path
            if value.startswith("/api/media/"):
                value = value[4:]
            path = _resolve_local_media_path(value)
            if path and Path(path).is_file() and path not in paths:
                paths.append(path)
    return paths


def _can_refresh_machine_fields(db, listing):
    from sqlalchemy import select
    from app.models.models import MarketplaceListing
    from app.services.archive_policy import listing_is_archived
    source = listing.source_metadata or {}
    if listing_is_archived(listing):
        return False
    status = str(getattr(listing.status, "value", listing.status)).lower()
    return (not listing.sold_at and not listing.ebay_listing_id
        and status not in {"ready", "posted", "published", "archived", "rejected"}
        and not any(source.get(key) for key in ("operator_approved_at", "approval_attempted_at", "operator_approved_by_user_id"))
        and not db.execute(select(MarketplaceListing.id).where(MarketplaceListing.listing_id == listing.id).limit(1)).first())


def run_timeline_research(db, listing, job):
    import asyncio
    from datetime import datetime, UTC
    from app.models.models import PricingResearchSession, ListingRevision
    from app.services.photo_enrichment import PhotoEnrichmentService
    from app.services.listing_provenance import is_human_owned_field
    now = datetime.now(UTC).replace(tzinfo=None)
    paths = timeline_photo_paths(listing)
    import hashlib, json
    from pathlib import Path
    input_signature = hashlib.sha256(json.dumps({"photos": [(path, Path(path).stat().st_size, Path(path).stat().st_mtime_ns) for path in paths],
        "slate": (listing.source_metadata or {}).get("source_facts") or (listing.source_metadata or {}).get("intake") or {}}, sort_keys=True, default=str).encode()).hexdigest()
    searches = research_searches(listing)
    session = PricingResearchSession(user_id=listing.user_id, listing_id=listing.id, job_id=job.id,
        status="RUNNING", source="timeline_automatic", search_query=(searches[0]["query"] if searches else "photo identification"),
        search_url=(searches[0]["url"] if searches else "https://lens.google/"))
    db.add(session); db.flush(); job.session_id = session.id; db.commit()
    try:
        pages = asyncio.run(collect_research_pages(searches, photo_path=paths[0] if paths else None))
    except Exception as exc:
        pages = [{"source": "browser", "status": "blocked", "error": str(exc)[:300]}]
    source = dict(listing.source_metadata or {})
    identity = {}
    identity_fields = ("title", "description", "category_suggestion", "item_specifics")
    before_identity = {field: getattr(listing, field) for field in identity_fields}
    recorded_fields = set()
    # Existing photo evidence path retains durable per-model token admission.
    # A previous successful review is reused on provider retries.
    previous = source.get("automatic_product_review") or {}
    identity_current = previous.get("version") == TIMELINE_RESEARCH_VERSION and previous.get("input_signature", input_signature) == input_signature
    from app.core.config import settings
    if paths and not identity_current and settings.openai_complimentary_traffic_eligible:
        context = {"version": TIMELINE_RESEARCH_VERSION, "title": listing.title,
            "specifics": listing.item_specifics or {}, "slate_facts": source.get("source_facts") or source.get("intake") or {},
            "search_observations": [{"source": p["source"], "text": p.get("text", "")[:2000]} for p in pages if p.get("status") == "observed"]}
        identity = PhotoEnrichmentService().enrich_group(paths, db=db, user_id=listing.user_id,
            lineage={"listing_id": listing.id, "operation": "timeline_research"}, research_context=context)
    synthesis = identity.get("group_synthesis") or {}
    vision = synthesis.get("group_ai_evidence") or {}
    confident = bool(vision.get("successful_batches") and not vision.get("failed_batches")
        and not vision.get("group_conflict") and float(vision.get("confidence") or 0) >= .8)
    changes = {}
    if confident:
        db.refresh(listing)
        source = dict(listing.source_metadata or {})
        source["automatic_product_review"] = {"version": TIMELINE_RESEARCH_VERSION, "reviewed_at": now.isoformat(), "input_signature": input_signature, "evidence": identity}
        facts = dict(identity.get("item_specifics") or {})
        for key in ("brand", "model", "mpn", "product_type", "color", "material"):
            value = (synthesis.get("identity") or {}).get(key)
            if value:
                facts[{"mpn": "MPN", "product_type": "Type"}.get(key, key.title())] = value
        identity["item_specifics"] = facts
        if _can_refresh_machine_fields(db, listing):
            for field in identity_fields:
                value = identity.get(field)
                if (value and not is_human_owned_field(source, field)
                        and getattr(listing, field) == before_identity[field] and value != getattr(listing, field)):
                    changes[field] = {"before": getattr(listing, field), "after": value}
                    setattr(listing, field, value)
        listing.source_metadata = source
        if changes:
            from app.services.preflight_queue import invalidate_marketplace_preflight
            for market_name in ("ebay", "facebook", "mercari", "etsy", "poshmark", "vinted", "offerup", "depop"):
                invalidate_marketplace_preflight(listing, market_name)
            db.add(ListingRevision(listing_id=listing.id, user_id=listing.user_id, operation="identity_research",
                changed_fields=dict(changes), marketplaces_targeted=[], sync_state="local", status="recorded",
                reason="Photo and search evidence review; prior values retained"))
            recorded_fields = set(changes)
        db.add(listing); db.commit()
        # Search again using the newly established product identity.
        new_searches = [s for s in research_searches(listing) if s not in searches]
        if new_searches:
            try:
                pages.extend(asyncio.run(collect_research_pages(new_searches)))
            except Exception as exc:
                pages.append({"source": "browser", "status": "blocked", "error": str(exc)[:300]})
    sold_count = persist_browser_sold_evidence(db, listing, session, pages)
    db.commit()
    try:
        analysis = asyncio.run(refresh_listing_external_pricing(db, listing))
    except Exception as exc:
        db.rollback()
        analysis = PricingIntelligenceService().recommend_price(db, listing.id, ignore_unproven_listing_price=True)
        analysis["external_research_warning"] = str(exc)[:300]
    # Apply only an evidence-qualified recommendation to a machine-owned draft.
    price = analysis.get("recommended_price")
    if (analysis.get("recommendation_eligible") is True and analysis.get("provenance") == "sold_comps"
            and int(analysis.get("verified_sold_comp_count") or 0) >= 3
            and price and (confident or identity_current)
            and not (listing.marketplace_data or {}).get("manual_price_override")
            and _can_refresh_machine_fields(db, listing)):
        for field in ("listing_price", "suggested_price"):
            if not is_human_owned_field(listing.source_metadata, field) and not is_human_owned_field(listing.source_metadata, "price"):
                changes[field] = {"before": getattr(listing, field), "after": price}
                setattr(listing, field, price)
    category_review = None
    if confident and _can_refresh_machine_fields(db, listing):
        from app.services.ebay_category_readiness_repair import repair_ebay_category_readiness
        try:
            category_review = asyncio.run(repair_ebay_category_readiness(db, listing, reason="automatic_timeline_identity_review"))
        except Exception as exc:
            category_review = {"status": "blocked", "error": str(exc)[:300]}
    if changes:
        from app.services.preflight_queue import invalidate_marketplace_preflight
        for marketplace in ("ebay", "facebook", "mercari", "etsy", "poshmark", "vinted", "offerup", "depop"):
            invalidate_marketplace_preflight(listing, marketplace)
        remaining_changes = {key: value for key, value in changes.items() if key not in recorded_fields}
        if remaining_changes:
            db.add(ListingRevision(listing_id=listing.id, user_id=listing.user_id, operation="automatic_research",
            changed_fields=remaining_changes, marketplaces_targeted=[], sync_state="local", status="recorded",
            reason="Automatic timeline evidence review; prior values retained; no remote publication"))
    identity_done = confident or identity_current
    complete = identity_done and analysis.get("recommendation_eligible") is True
    analysis["external_sold_comparable_count"] = sold_count
    session.status = "COMPLETED" if complete else "BLOCKED"
    session.captured_at = now
    session.capture_metadata = {"version": TIMELINE_RESEARCH_VERSION, "pages": pages,
        "identity_reviewed": identity_done, "identity_result": identity, "analysis": {"recommendation": analysis, "generated_at": now.isoformat()},
        "verified_sold_observations": sold_count, "category_review": category_review, "changed_fields": list(changes),
        "search_queries": [{"query": s["query"], "search_url": s["url"], "label": s["source"]} for s in research_searches(listing)],
        "product_identity": {"title": listing.title, **(listing.item_specifics or {})}}
    job.status = "TIMELINE_COMPLETE" if complete else "TIMELINE_WAITING"
    from app.core.config import settings
    ai_status = "eligible" if settings.openai_complimentary_traffic_eligible else "complimentary_eligibility_not_verified"
    session.capture_metadata = {**session.capture_metadata, "ai_admission": ai_status}
    job.error_detail = None if complete else (f"AI admission: {ai_status}. Identity review or qualified price evidence still required; retry scheduled. " +
        "; ".join(p.get("error", "") for p in pages if p.get("status") == "blocked"))[:1000]
    market = dict(listing.marketplace_data or {})
    market["pricing_analysis"] = analysis
    market["automatic_research"] = {"session_id": session.id, "job_id": job.id, "status": job.status,
        "reviewed_at": now.isoformat(), "identity_reviewed": identity_done, "verified_sold_count": sold_count}
    listing.marketplace_data = market
    db.add(listing); db.add(session); db.add(job); db.commit()
    return {"listing_id": listing.id, "job_id": job.id, "session_id": session.id, "status": job.status,
        "identity_reviewed": identity_done, "sold_count": sold_count, "changed_fields": list(changes)}


def resume_timeline_research(db, *, limit=2, dry_run=False):
    from datetime import datetime, UTC, timedelta
    from sqlalchemy import select, func, or_, text
    from app.models.models import PricingResearchJob
    from app.models.enums import ListingStatus
    now = datetime.now(UTC).replace(tzinfo=None)
    limit = max(1, min(int(limit), 5))
    lock = None
    try:
        # Session-level lock survives commits in provider/accounting helpers.
        if not dry_run and db.bind.dialect.name == "postgresql":
            lock = db.bind.connect()
            if not lock.execute(text("SELECT pg_try_advisory_lock(731904226)")).scalar():
                return {"status": "already_running", "selected": 0}
        latest = select(PricingResearchJob.listing_id.label("listing_id"),
            func.max(PricingResearchJob.updated_at).label("last_attempt")).where(
                PricingResearchJob.status.like("TIMELINE_%")).group_by(PricingResearchJob.listing_id).subquery()
        recent = select(PricingResearchJob.id).where(PricingResearchJob.listing_id == Listing.id,
            or_((PricingResearchJob.status == "TIMELINE_COMPLETE") & (PricingResearchJob.updated_at > now - timedelta(days=14)),
                (PricingResearchJob.status.in_(["TIMELINE_WAITING", "TIMELINE_FAILED"])) & (PricingResearchJob.updated_at > now - timedelta(hours=6)),
                (PricingResearchJob.status == "TIMELINE_RUNNING") & (PricingResearchJob.updated_at > now - timedelta(hours=1)))).exists()
        rows = db.execute(select(Listing).outerjoin(latest, latest.c.listing_id == Listing.id).where(
            Listing.source_type.in_(TIMELINE_SOURCES), Listing.sold_at.is_(None),
            Listing.status.notin_([ListingStatus.archived, ListingStatus.rejected]), ~recent
        ).order_by(latest.c.last_attempt.asc().nullsfirst(), Listing.id.asc()).limit(limit)).scalars().all()
        if dry_run:
            return {"selected": len(rows), "listing_ids": [row.id for row in rows], "dry_run": True}
        results = []
        for listing in rows:
            listing_id = listing.id
            job = PricingResearchJob(listing_id=listing_id, user_id=listing.user_id, status="TIMELINE_RUNNING", attempt_count=1)
            db.add(job); db.commit(); job_id = job.id
            try:
                results.append(run_timeline_research(db, listing, job))
            except Exception as exc:
                db.rollback()
                job = db.get(PricingResearchJob, job_id)
                job.status = "TIMELINE_FAILED"; job.error_detail = str(exc)[:1000]
                db.add(job); db.commit()
                results.append({"listing_id": listing_id, "status": job.status, "error": job.error_detail})
        return {"selected": len(rows), "items": results}
    finally:
        if lock is not None:
            lock.execute(text("SELECT pg_advisory_unlock(731904226)")); lock.close()
