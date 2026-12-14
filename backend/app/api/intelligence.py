from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, HttpUrl
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit
from sqlalchemy.orm import Session

from app.api.schemas import PricingApplyRequest, PricingBulkRequest
from app.core.auth import ensure_user_owns_resource, get_current_user, resolve_user_scope
from app.core.database import get_db
from app.models.enums import ListingStatus, MarketplaceListingStatus, MarketplaceName
from app.models.models import Listing, ListingRevision, MarketplaceCrosspostJob, MarketplaceListing, PricingResearchComparable, PricingResearchJob, PricingResearchSession, User
from app.services.alert_service import AlertService
from app.services.analytics_service import AnalyticsService
from app.services.listing_optimizer_service import ListingOptimizerService
from app.services.prediction_service import PredictionService
from app.services.pricing_intelligence_service import PricingIntelligenceService
from app.services.external_pricing_research import refresh_listing_external_pricing
from app.services.ebay_service import EbayIntegrationError
from app.services.pricing_research_service import STALE_PRICING_DAYS, compute_listing_quality_summary, validate_marketplace_readiness
from app.services.canonical_readiness import canonical_listing_readiness
from app.services.ebay_fitment_research import research_ebay_product_fitment
from app.services.ebay_service import get_or_refresh_account
from app.services.ebay_operator_capture import parse_operator_clipboard
from app.services.pricing_research_service import PricingResearchService

router = APIRouter()


class PricingDecisionRequest(BaseModel):
    action: str = Field(min_length=1, max_length=32)


class PricingResearchDecisionRequest(BaseModel):
    action: str = Field(pattern="^KEEP_CURRENT_PRICE$")


class PricingEvidenceCapture(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    price: float = Field(gt=0, le=10000000)
    shipping_price: float | None = Field(default=None, ge=0, le=1000000)
    currency: str = Field(default="USD", min_length=3, max_length=8)
    condition: str | None = Field(default=None, max_length=80)
    sold_date: datetime | None = None
    source_url: HttpUrl
    source_record_id: str | None = Field(default=None, max_length=255)
    identifiers: dict[str, str] = Field(default_factory=dict)


class PricingCaptureRequest(BaseModel):
    comparables: list[PricingEvidenceCapture] = Field(min_length=1, max_length=100)
    capture_page_url: HttpUrl


class PricingClipboardCaptureRequest(BaseModel):
    capture_page_url: HttpUrl
    html_fragment: str = Field(default="", max_length=250000)
    plain_text: str = Field(default="", max_length=250000)
    operator_attests_sold: bool = False


@router.get("/analytics/overview")
def analytics_overview(
    user_id: int | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return AnalyticsService().compute_overview(db, resolve_user_scope(current_user, user_id))


@router.get("/analytics/dashboard")
def analytics_dashboard(
    user_id: int | None = Query(None),
    days: int = Query(30, ge=7, le=365),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return AnalyticsService().dashboard(db, resolve_user_scope(current_user, user_id), days=days)


@router.get("/analytics/listings/{listing_id}")
def analytics_listing(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    try:
        return AnalyticsService().listing_detail(db, listing_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/pricing/recommendations/{listing_id}")
def pricing_recommendation(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    try:
        return PricingIntelligenceService().recommend_price(db, listing_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/pricing/research-sessions/{listing_id}")
def create_pricing_research_session(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create an ordinary public eBay Sold Items search; no page extraction occurs."""
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    specifics = listing.item_specifics if isinstance(listing.item_specifics, dict) else {}
    source = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
    normalized = {str(key).strip().casefold(): value for key, value in {**source, **specifics}.items()}
    def fact(*keys):
        return next((" ".join(str(normalized.get(key.casefold()) or "").split()) for key in keys if str(normalized.get(key.casefold()) or "").strip()), "")
    brand = fact("brand", "brand name", "manufacturer")
    manufacturer = fact("manufacturer", "manufacturer name")
    model = fact("model", "model number")
    mpn = fact("mpn", "part number", "manufacturer part number")
    model = model or mpn
    gtin = fact("upc", "gtin", "ean", "barcode")
    identity = {
        "brand": brand, "manufacturer": manufacturer, "model": model, "mpn": mpn,
        "gtin": gtin, "capacity": fact("capacity"), "size": fact("size"),
        "variant": fact("variant"), "generation": fact("generation"),
        "pack_count": fact("pack count", "pack", "number of items"),
        "condition": str(listing.condition or "").strip(),
    }
    variant = next((identity[key] for key in ("capacity", "size", "variant", "generation", "pack_count") if identity[key]), "")
    title = " ".join(str(listing.title or "").split())
    raw_queries = []
    if gtin: raw_queries.append(("Exact GTIN", gtin))
    if brand and model: raw_queries.append(("Brand + model", f"{brand} {model}"))
    if model: raw_queries.append(("Model number", model))
    if brand and variant: raw_queries.append(("Brand + variant", f"{brand} {variant}"))
    if title: raw_queries.append(("Product title", title[:120]))
    queries = []
    seen_queries = set()
    for label, value in raw_queries:
        query = " ".join(value.split())[:120]
        if query and query.casefold() not in seen_queries:
            seen_queries.add(query.casefold())
            queries.append({"label": label, "query": query,
                "search_url": "https://www.ebay.com/sch/i.html?" + urlencode({"_nkw": query, "LH_Sold": "1", "LH_Complete": "1"})})
    if not queries:
        raise HTTPException(status_code=409, detail="Add a product title, barcode, brand, or model before opening research.")
    search, url = queries[0]["query"], queries[0]["search_url"]
    job = PricingResearchJob(user_id=current_user.id, listing_id=listing.id, status="READY_FOR_OPERATOR")
    db.add(job); db.flush()
    session = PricingResearchSession(user_id=current_user.id, listing_id=listing.id, job_id=job.id,
        status="READY", search_query=search, search_url=url, source="ebay_sold_search",
        capture_metadata={"search_queries": queries, "product_identity": {**identity, "title": title}})
    db.add(session); db.flush()
    job.session_id = session.id
    db.commit()
    return {"job_id": job.id, "session_id": session.id, "status": session.status,
            "search_query": search, "search_url": url,
            "search_queries": queries, "capture_guidance": "Ordinary eBay Sold Items search. The paired extension opens the search but does not read eBay page content. Select and copy visible result cards, then paste into PosterPro. Clipboard observations are operator attested or unverified, never independently verified."}


@router.get("/pricing/research-sessions/{session_id}")
def get_pricing_research_session(session_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    session = db.get(PricingResearchSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Pricing research session not found")
    ensure_user_owns_resource(current_user, session.user_id)
    comps = db.query(PricingResearchComparable).filter_by(session_id=session.id).order_by(PricingResearchComparable.id).all()
    metadata = session.capture_metadata if isinstance(session.capture_metadata, dict) else {}
    return {"id": session.id, "session_id": session.id, "listing_id": session.listing_id, "status": session.status,
            "search_query": session.search_query, "search_url": session.search_url,
            "search_queries": metadata.get("search_queries") or [],
            "product_identity": metadata.get("product_identity") or {},
            "analysis": metadata.get("analysis"),
            "analysis_history": metadata.get("analysis_snapshots") or [],
            "decisions": metadata.get("decisions") or [],
            "created_at": session.created_at.isoformat(), "comparables": [
                {"id": c.id, "title": c.title, "price": c.price, "shipping_price": c.shipping_price,
                 "currency": c.currency, "condition": c.condition, "sold_date": c.sold_date.isoformat() if c.sold_date else None,
                 "source_url": c.source_url, "evidence_type": c.evidence_type,
                 "verification_status": c.verification_status, "match_confidence": c.match_confidence,
                 "match_reason": c.match_reason, "evidence_provenance": c.evidence_provenance,
                 "product_identifiers": c.product_identifiers} for c in comps]}


@router.get("/pricing/research-sessions/listing/{listing_id}/latest")
def get_latest_listing_pricing_research(listing_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    session = db.query(PricingResearchSession).filter_by(listing_id=listing.id, user_id=current_user.id).order_by(PricingResearchSession.created_at.desc(), PricingResearchSession.id.desc()).first()
    if not session:
        return {"session": None}
    result = get_pricing_research_session(session.id, db, current_user)
    return {"session": result}


@router.post("/pricing/research-sessions/{session_id}/capture-clipboard")
def capture_pricing_clipboard(session_id: int, payload: PricingClipboardCaptureRequest,
        db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Structure only the result fragment explicitly copied by the operator."""
    session = db.get(PricingResearchSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Pricing research session not found")
    ensure_user_owns_resource(current_user, session.user_id)
    page = str(payload.capture_page_url)
    metadata = dict(session.capture_metadata or {})
    allowed_queries = {" ".join(str(item.get("query") or "").split()).casefold()
        for item in metadata.get("search_queries", []) if isinstance(item, dict)}
    if not allowed_queries:
        allowed_queries = {" ".join(str(session.search_query or "").split()).casefold()}
    page_parts = urlsplit(page)
    page_query = " ".join(parse_qs(page_parts.query).get("_nkw", [""])[0].split()).casefold()
    if (page_parts.scheme != "https" or page_parts.netloc != "www.ebay.com" or page_parts.path != "/sch/i.html"
        or page_query not in allowed_queries):
        raise HTTPException(status_code=422, detail="Capture URL must be one of this research session's generated searches.")
    try:
        capture = parse_operator_clipboard(payload.html_fragment, payload.plain_text, page)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not capture["comparables"]:
        raise HTTPException(status_code=422, detail="No eBay item cards with a title, price, and item link were found in the copied selection. Select visible result cards, copy, and paste again.")
    identity = metadata.get("product_identity") if isinstance(metadata.get("product_identity"), dict) else {}
    identifiers = {key: str(identity.get(key) or "") for key in ("brand", "model", "mpn", "gtin", "upc", "ean", "manufacturer", "capacity", "size", "variant", "generation", "pack count") if identity.get(key)}
    created, duplicates, attested, exclusions = 0, 0, 0, 0
    from datetime import datetime
    for row in capture["comparables"]:
        existing = db.query(PricingResearchComparable).filter_by(session_id=session.id, source_record_id=row["source_record_id"]).first()
        if existing:
            duplicates += 1
            continue
        status = row["page_status_evidence"]
        attestation_allowed = bool(payload.operator_attests_sold and status == "UNVERIFIED"
            and row.get("sold_date_text") and not row.get("attestation_block_reason"))
        if status == "COMPLETED_UNSOLD":
            verification_status = "COMPLETED_UNSOLD"
            exclusions += 1
        elif attestation_allowed:
            verification_status = "OPERATOR_ATTESTED_SOLD"
            attested += 1
        else:
            verification_status = "UNVERIFIED"
            exclusions += 1
        sold_date = None
        raw_date = row.get("sold_date_text")
        if raw_date:
            for fmt in ("%b %d, %Y", "%B %d, %Y", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"):
                try:
                    sold_date = datetime.strptime(raw_date.replace(",", ""), fmt.replace(",", ""))
                    break
                except ValueError:
                    continue
        provenance = {
            "capture_page_url": page, "capture_method": capture["capture_method"],
            "capture_hash": capture["capture_hash"], "display_text_hash": row["display_text_hash"],
            "captured_at": datetime.now(UTC).isoformat(), "operator_id": current_user.id,
            "operator_attested_sold": bool(attestation_allowed),
            "attestation_block_reason": row.get("attestation_block_reason"),
            "status_evidence": row["page_status_evidence"], "sold_date_text": raw_date,
        }
        observed_identifiers = {}
        title_fold = row["title"].casefold()
        for key, value in identifiers.items():
            if value and value.casefold() in title_fold:
                observed_identifiers[key] = value
        db.add(PricingResearchComparable(
            session_id=session.id, listing_id=session.listing_id, source_record_id=row["source_record_id"],
            title=row["title"], price=row["price"], shipping_price=row["shipping_price"], currency=row["currency"],
            condition=row["condition"], sold_date=sold_date, product_identifiers=observed_identifiers,
            source_url=row["source_url"], evidence_type="OPERATOR_CLIPBOARD_CAPTURE",
            verification_status=verification_status, match_confidence=0,
            match_reason="Awaiting independent product-match scoring by PricingResearchService.", evidence_provenance=provenance))
        created += 1
    db.flush()
    pricing = PricingIntelligenceService().recommend_price(db, session.listing_id)
    scored_by_id = {}
    for result_key in ("included_comps", "excluded_comps"):
        for comp in pricing.get(result_key, []) if isinstance(pricing.get(result_key), list) else []:
            if comp.get("source_record_id"):
                scored_by_id[str(comp["source_record_id"])] = comp
    for comp_row in db.query(PricingResearchComparable).filter_by(session_id=session.id).all():
        scored = scored_by_id.get(str(comp_row.source_record_id or ""))
        if scored:
            comp_row.match_confidence = float(scored.get("relevance_score") or 0)
            comp_row.match_reason = str(scored.get("reason_excluded") or scored.get("reason_included") or "Scored by PricingResearchService")
            db.add(comp_row)
    session = db.get(PricingResearchSession, session_id)
    metadata = dict(session.capture_metadata or {})
    snapshot = {"calculation_version": "pricing-research-v2", "generated_at": datetime.now(UTC).isoformat(),
        "recommendation": pricing, "captured": created, "duplicates": duplicates,
        "operator_attested_sold": attested, "unverified_or_excluded": exclusions}
    metadata["analysis"] = snapshot
    metadata["analysis_snapshots"] = [*(metadata.get("analysis_snapshots") or []), snapshot][-20:]
    metadata["last_capture"] = {"capture_hash": capture["capture_hash"], "capture_method": capture["capture_method"],
        "operator_id": current_user.id, "captured_at": snapshot["generated_at"], "parsed_count": capture["parsed_count"],
        "truncated": capture["truncated"]}
    session.capture_metadata = metadata
    session.status = "CAPTURED"
    session.captured_at = datetime.now(UTC)
    db.add(session); db.commit()
    return {"session_id": session.id, "captured": created, "duplicates": duplicates,
        "operator_attested_sold": attested, "unverified_or_excluded": exclusions,
        "verification_status": "OPERATOR_ATTESTED_SOLD" if attested else "UNVERIFIED",
        "recommendation": pricing, "analysis": snapshot}


@router.post("/pricing/research-sessions/{session_id}/decision")
def decide_pricing_research(session_id: int, payload: PricingResearchDecisionRequest,
        db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    session = db.get(PricingResearchSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Pricing research session not found")
    ensure_user_owns_resource(current_user, session.user_id)
    listing = db.get(Listing, session.listing_id)
    metadata = dict(session.capture_metadata or {})
    decisions = list(metadata.get("decisions") or [])
    decisions.append({"action": "KEEP_CURRENT_PRICE", "operator_id": current_user.id,
        "decided_at": datetime.now(UTC).isoformat(), "current_price": listing.listing_price or listing.suggested_price})
    metadata["decisions"] = decisions[-50:]
    session.capture_metadata = metadata
    db.add(session); db.commit()
    return {"session_id": session.id, "decision": "KEEP_CURRENT_PRICE", "current_price_preserved": True}


@router.post("/pricing/research-sessions/{session_id}/capture")
def capture_pricing_research(session_id: int, payload: PricingCaptureRequest,
        db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Persist operator-provided observations as unverified evidence, never sold proof."""
    session = db.get(PricingResearchSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Pricing research session not found")
    ensure_user_owns_resource(current_user, session.user_id)
    page = str(payload.capture_page_url)
    if not page.startswith("https://www.ebay.com/"):
        raise HTTPException(status_code=422, detail="Capture page must be an eBay HTTPS page.")
    created = 0
    for row in payload.comparables:
        url = str(row.source_url)
        if not url.startswith("https://www.ebay.com/itm/"):
            raise HTTPException(status_code=422, detail="Comparable links must be eBay item URLs.")
        comp = PricingResearchComparable(session_id=session.id, listing_id=session.listing_id,
            source_record_id=row.source_record_id, title=row.title, price=row.price,
            shipping_price=row.shipping_price, currency=row.currency.upper(), condition=row.condition,
            sold_date=row.sold_date, product_identifiers=row.identifiers, source_url=url,
            evidence_type="OPERATOR_SUPPLIED", verification_status="UNVERIFIED",
            match_confidence=0, match_reason="Operator supplied observation; sold status and product identity have not been verified by a trusted browser adapter.",
            evidence_provenance={"capture_page_url": page, "capture_method": "authenticated_operator_entry", "sold_claim": "unverified"})
        db.add(comp); created += 1
    session.status = "CAPTURED_UNVERIFIED"
    session.captured_at = datetime.utcnow()
    session.capture_metadata = {"capture_page_url": page, "count": created}
    db.commit()
    return {"session_id": session.id, "captured": created, "verification_status": "UNVERIFIED",
            "recommendation_eligible": False, "message": "Evidence is persisted for review but does not count as a verified sold comparable."}


@router.post("/pricing/recommendations/{listing_id}/refresh")
async def refresh_pricing_recommendation(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    try:
        pricing = await refresh_listing_external_pricing(db, listing)
    except EbayIntegrationError as exc:
        prior = listing.marketplace_data.get("pricing_analysis") if isinstance(listing.marketplace_data, dict) else None
        return {
            **(prior if isinstance(prior, dict) else {}),
            "external_research_status": "unavailable",
            "external_research_error": str(exc),
            "external_sold_comparable_count": 0,
            "external_active_asking_count": 0,
        }
    return pricing


@router.post("/listings/{listing_id}/fitment/research")
async def research_listing_fitment(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Persist read-only eBay catalog/fitment evidence without editing a listing."""
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    try:
        account = await get_or_refresh_account(current_user.id, db)
        evidence = await research_ebay_product_fitment(listing, account)
    except EbayIntegrationError as exc:
        evidence = {
            "status": "provider_unavailable",
            "researched_at": datetime.now(UTC).isoformat(),
            "source": "ebay_catalog_and_motors_metadata",
            "candidates": [],
            "compatibilities": [],
            "blocker": str(exc),
        }
    marketplace_data = dict(listing.marketplace_data or {})
    prior_fitment = marketplace_data.get("vehicle_fitment_research")
    if isinstance(prior_fitment, dict) and isinstance(prior_fitment.get("manufacturer_sources"), list):
        # Retain separately sourced manufacturer evidence when refreshing the
        # eBay catalog side; provider absence must not erase other provenance.
        evidence["manufacturer_sources"] = prior_fitment["manufacturer_sources"]
    marketplace_data["vehicle_fitment_research"] = evidence
    listing.marketplace_data = marketplace_data
    db.add(listing)
    db.commit()
    return {
        **evidence,
        "listing_id": listing.id,
        "listing_content_changed": False,
        "readiness_changed": False,
    }


@router.post("/pricing/recommendations/{listing_id}/apply")
def apply_pricing_recommendation(
    listing_id: int,
    payload: PricingApplyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    live_publications = db.query(MarketplaceListing).filter(
        MarketplaceListing.listing_id == listing.id,
        MarketplaceListing.status.in_([MarketplaceListingStatus.PUBLISHED, MarketplaceListingStatus.UPDATED]),
        MarketplaceListing.marketplace_listing_id.is_not(None),
    ).count()
    if live_publications:
        raise HTTPException(status_code=409, detail="This item has a live publication. Use an exact marketplace preview and approval-gated revision; a local price apply is not allowed to change its desired price silently.")
    pricing = PricingIntelligenceService().recommend_price(db, listing_id)
    reason = str(payload.override_reason or "").strip()
    if payload.operator_entered_price is not None:
        if not reason:
            raise HTTPException(status_code=422, detail="A documented reason is required with an operator-entered price.")
        price = round(float(payload.operator_entered_price), 2)
        strategy = "operator_override"
    else:
        if pricing.get("recommendation_eligible") is not True:
            raise HTTPException(status_code=409, detail=str(pricing.get("publication_price_blocker") or "Pricing evidence is insufficient; enter an explicit operator price and reason to continue."))
        strategy = str(payload.strategy or "recommended").strip().lower()
        if strategy == "quick_sale":
            price = pricing.get("quick_sale_price")
        elif strategy == "floor":
            price = pricing.get("floor_price")
        elif strategy == "stretch":
            price = pricing.get("stretch_price")
        else:
            price = pricing.get("recommended_price")
        if price is None or float(price) <= 0:
            raise HTTPException(status_code=409, detail="No valid research-supported price is available to apply.")
    prior_price = listing.listing_price or listing.suggested_price
    listing.suggested_price = price
    listing.listing_price = price
    marketplace_data = dict(listing.marketplace_data or {})
    if payload.operator_entered_price is not None:
        marketplace_data["manual_price_override"] = price
        marketplace_data["manual_price_override_reason"] = reason
    listing.marketplace_data = marketplace_data
    db.add(listing)
    if payload.research_session_id:
        session = db.query(PricingResearchSession).filter_by(
            id=payload.research_session_id, listing_id=listing.id, user_id=current_user.id,
        ).first()
        if not session:
            raise HTTPException(status_code=404, detail="Pricing research session not found for this listing.")
        research_metadata = dict(session.capture_metadata or {})
        decisions = list(research_metadata.get("decisions") or [])
        decisions.append({"action": "APPROVE_PRICE", "operator_id": current_user.id,
            "decided_at": datetime.now(UTC).isoformat(), "strategy": strategy,
            "applied_price": price, "prior_price": prior_price})
        research_metadata["decisions"] = decisions[-50:]
        session.capture_metadata = research_metadata
        db.add(session)
    db.commit()
    db.refresh(listing)
    return {
        "listing_id": listing.id,
        "applied_price": price,
        "strategy": strategy,
        "pricing_analysis": pricing,
    }


@router.post("/pricing/recommendations/{listing_id}/decision")
def decide_underpricing(
    listing_id: int,
    payload: PricingDecisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Record one of the three operator decisions for strong sold-comp risk."""
    action = payload.action.strip().lower()
    if action not in {"leave_price_as_is", "auto_fix_price", "pause_listing"}:
        raise HTTPException(status_code=422, detail="Choose leave_price_as_is, auto_fix_price, or pause_listing.")
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    pricing = PricingIntelligenceService().recommend_price(db, listing_id)
    risk = pricing.get("underpricing_risk") if isinstance(pricing.get("underpricing_risk"), dict) else {}
    if risk.get("level") not in {"POTENTIAL", "SEVERE"} or not risk.get("evidence_signature"):
        raise HTTPException(status_code=409, detail="There is no current high-confidence underpricing alert to resolve.")

    marketplace_data = dict(listing.marketplace_data or {})
    active_rows = db.query(MarketplaceListing).filter(
        MarketplaceListing.listing_id == listing.id,
        MarketplaceListing.status.in_([MarketplaceListingStatus.PUBLISHED, MarketplaceListingStatus.UPDATED]),
    ).all()
    active = {str(row.marketplace.value if hasattr(row.marketplace, "value") else row.marketplace).lower(): row for row in active_rows if row.marketplace_listing_id}
    result: dict = {"listing_id": listing.id, "action": action, "active_marketplaces": sorted(active), "jobs": [], "manual_end_required": []}

    if action == "leave_price_as_is":
        marketplace_data["pricing_underpricing_acknowledgement"] = {
            "evidence_signature": risk["evidence_signature"],
            "acknowledged_at": datetime.now(UTC).isoformat(),
            "acknowledged_by": current_user.id,
            "price": risk.get("current_price"),
            "sold_median": risk.get("sold_median"),
        }
        marketplace_data["manual_price_override"] = risk.get("current_price")
        marketplace_data["manual_price_override_reason"] = "Operator intentionally acknowledged the high-confidence pricing warning."
        db.add(listing); listing.marketplace_data = marketplace_data; db.commit()
        result["status"] = "ACKNOWLEDGED"
        result["price_preserved"] = risk.get("current_price")
        return result

    if action == "auto_fix_price":
        old_price = listing.listing_price or listing.suggested_price
        new_price = pricing.get("recommended_price")
        if not new_price or float(new_price) <= 0:
            raise HTTPException(status_code=409, detail="A safe recommended price is not available.")
        listing.listing_price = float(new_price)
        listing.suggested_price = float(new_price)
        marketplace_data.pop("pricing_review_pause", None)
        marketplace_data.pop("pricing_underpricing_acknowledgement", None)
        marketplace_data["manual_price_override_reason"] = None
        listing.marketplace_data = marketplace_data
        targets = [market for market in sorted(active) if market == "ebay" and bool(listing.ebay_listing_id) or market != "ebay"]
        revision_no = int(marketplace_data.get("posterpro_revision") or 0) + 1
        changed = {"listing_price": {"before": old_price, "after": float(new_price)}}
        revision = ListingRevision(listing_id=listing.id, user_id=current_user.id, revision=revision_no, operation="pricing_auto_fix", changed_fields=changed, marketplaces_targeted=targets, sync_state="update_queued" if targets else "local", status="queued" if targets else "recorded")
        db.add(revision); db.flush()
        for market in targets:
            identity = active[market].marketplace_listing_id
            job = MarketplaceCrosspostJob(
                user_id=current_user.id,
                listing_id=listing.id,
                source_marketplace="posterpro",
                target_marketplaces=[market],
                requested_mode="pricing_auto_fix_update",
                status="queued",
                priority=0,
                requested_by=current_user.id,
                execution_plan={"operation": "update", "revision": revision_no, "revision_id": revision.id, "external_listing_id": identity, "changed_fields": changed},
            )
            db.add(job); db.flush()
            result["jobs"].append({"job_id": job.id, "marketplace": market, "status": "queued", "external_listing_id": identity})
        marketplace_data["posterpro_revision"] = revision_no
        marketplace_data["sync_state"] = "update_queued" if targets else "local"
        listing.marketplace_data = marketplace_data
        db.add(listing); db.commit()
        for item in result["jobs"]:
            try:
                from app.api.marketplace_jobs import _enqueue_priority
                from app.workers.tasks import process_marketplace_crosspost_job_task
                task = _enqueue_priority(process_marketplace_crosspost_job_task, item["job_id"], 0)
                db.query(MarketplaceCrosspostJob).filter(MarketplaceCrosspostJob.id == item["job_id"]).update({"task_id": task.id})
                item["task_id"] = task.id
            except Exception as exc:
                # The durable job remains visible/retryable if the task broker is unavailable.
                item["dispatch_error"] = type(exc).__name__
        db.commit()
        result.update({"status": "PRICE_UPDATED", "old_price": old_price, "applied_price": float(new_price), "sync_state": marketplace_data["sync_state"]})
        return result

    marketplace_data["pricing_review_pause"] = {"active": True, "reason": "High-confidence underpricing review", "set_at": datetime.now(UTC).isoformat(), "evidence_signature": risk["evidence_signature"]}
    if not active:
        listing.status = ListingStatus.draft
    listing.marketplace_data = marketplace_data
    db.add(listing); db.commit()
    direct_end_job_ids: list[int] = []
    for market, row in active.items():
        if market == MarketplaceName.ebay.value:
            external_id = str(row.marketplace_listing_id or listing.ebay_listing_id or "").strip()
            if not external_id or external_id != str(listing.ebay_listing_id or "").strip():
                result["manual_end_required"].append({"marketplace": market, "external_listing_id": external_id or None, "reason": "The active eBay record does not match the listing's confirmed external identity; no remote action was queued."})
                continue
            pending_jobs = db.query(MarketplaceCrosspostJob).filter(
                MarketplaceCrosspostJob.user_id == current_user.id,
                MarketplaceCrosspostJob.listing_id == listing.id,
                MarketplaceCrosspostJob.status.in_(["queued", "running"]),
            ).order_by(MarketplaceCrosspostJob.created_at.desc()).all()
            existing_end = next((job for job in pending_jobs if market in (job.target_marketplaces or []) and str((job.execution_plan or {}).get("operation") or "").lower() == "end"), None)
            if existing_end:
                direct_end_job_ids.append(existing_end.id)
                result["jobs"].append({"job_id": existing_end.id, "marketplace": market, "status": existing_end.status, "action": "END", "deduplicated": True, "external_listing_id": external_id})
                continue
            end_job = MarketplaceCrosspostJob(
                user_id=current_user.id,
                listing_id=listing.id,
                source_marketplace="posterpro",
                target_marketplaces=[market],
                requested_mode="pricing_pause_end",
                status="queued",
                priority=0,
                requested_by=current_user.id,
                execution_plan={"operation": "end", "external_listing_id": external_id, "reason": "pricing_review_pause"},
            )
            db.add(end_job); db.flush(); direct_end_job_ids.append(end_job.id)
            result["jobs"].append({"job_id": end_job.id, "marketplace": market, "status": "queued", "action": "END", "external_listing_id": external_id})
            continue
        try:
            from app.services.marketplace_extension_jobs import queue_extension_marketplace_action
            job, created = queue_extension_marketplace_action(db, user_id=current_user.id, listing=listing, marketplace=market, action="END", priority=0)
            result["jobs"].append({"job_id": job.id, "marketplace": market, "status": job.status, "action": "END", "deduplicated": not created, "external_listing_id": job.external_listing_id})
        except Exception as exc:
            result["manual_end_required"].append({"marketplace": market, "external_listing_id": row.marketplace_listing_id, "reason": str(exc)[:240]})
    db.commit()
    if direct_end_job_ids:
        try:
            from app.api.marketplace_jobs import _enqueue_priority
            from app.workers.tasks import process_marketplace_crosspost_job_task
            for job_id in dict.fromkeys(direct_end_job_ids):
                task = _enqueue_priority(process_marketplace_crosspost_job_task, job_id, 0)
                db.query(MarketplaceCrosspostJob).filter(MarketplaceCrosspostJob.id == job_id).update({"task_id": task.id})
            db.commit()
        except Exception as exc:
            # The durable queued job is also picked up by the periodic dispatcher.
            for item in result["jobs"]:
                if item.get("job_id") in direct_end_job_ids:
                    item["dispatch_deferred"] = type(exc).__name__
    result.update({"status": "PAUSED_FOR_REVIEW", "publishing_blocked": True})
    return result


@router.post("/pricing/recommendations/bulk")
def bulk_pricing_action(
    payload: PricingBulkRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    results: list[dict] = []
    action = str(payload.action or "refresh").strip().lower()
    for listing_id in payload.listing_ids:
        listing = db.get(Listing, listing_id)
        if not listing:
            continue
        ensure_user_owns_resource(current_user, listing.user_id)
        if action == "add_manual_comp":
            marketplace_data = dict(listing.marketplace_data or {})
            manual = marketplace_data.get("pricing_manual_comps")
            if not isinstance(manual, list):
                manual = []
            if payload.manual_comp:
                manual.append(payload.manual_comp)
            marketplace_data["pricing_manual_comps"] = manual
            listing.marketplace_data = marketplace_data
            db.add(listing)
            db.commit()
            results.append({"listing_id": listing.id, "status": "updated_manual_comp"})
            continue

        pricing = PricingIntelligenceService().recommend_price(db, listing_id)
        if action == "apply_quick_sale":
            listing.suggested_price = pricing.get("quick_sale_price")
            listing.listing_price = pricing.get("quick_sale_price")
        elif action == "apply_recommended":
            listing.suggested_price = pricing.get("recommended_price")
            listing.listing_price = pricing.get("recommended_price")
        elif action == "apply_floor":
            listing.suggested_price = pricing.get("floor_price")
            listing.listing_price = pricing.get("floor_price")
        db.add(listing)
        db.commit()
        results.append({"listing_id": listing.id, "status": action, "pricing_analysis": pricing})
    return {"results": results}


@router.get("/listings/{listing_id}/readiness")
def get_listing_readiness(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    pricing = ((listing.marketplace_data or {}).get("pricing_analysis") or {}) if isinstance(listing.marketplace_data, dict) else {}
    targets = sorted({str(value).strip().lower() for value in ((listing.marketplace_data or {}).get("targets") or []) if str(value).strip()}) if isinstance(listing.marketplace_data, dict) else []
    targets = targets or ["ebay"]
    canonical = canonical_listing_readiness(listing)
    destination_readiness = {market: canonical_listing_readiness(listing, marketplace=market) for market in targets}
    return {
        "listing_id": listing.id,
        "canonical": canonical,
        "destinations": destination_readiness,
        "quality_summary": compute_listing_quality_summary(listing, pricing_analysis=pricing),
        "ebay_blockers": validate_marketplace_readiness(listing=listing, marketplace="ebay", pricing_analysis=pricing),
        "facebook_blockers": validate_marketplace_readiness(listing=listing, marketplace="facebook", pricing_analysis=pricing),
        "stale_pricing_days": STALE_PRICING_DAYS,
    }


@router.post("/listings/{listing_id}/optimize")
def optimize_listing(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    try:
        return ListingOptimizerService().optimize_listing(db, listing_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/predictions/{listing_id}")
def get_prediction(
    listing_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    listing = db.get(Listing, listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    ensure_user_owns_resource(current_user, listing.user_id)
    try:
        return PredictionService().predict_sell_through(db, listing_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/alerts")
def get_alerts(
    user_id: int | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return {"alerts": AlertService().generate_alerts(db, resolve_user_scope(current_user, user_id))}
