from __future__ import annotations

from typing import Any

from app.models.models import Listing
from app.services.shipping_profitability_policy import ebay_fulfillment_policy_for_price
from app.services.customer_description import sanitize_customer_description


MARKETPLACE_DESCRIPTION_LIMITS = {"mercari": 1000, "vinted": 1000, "poshmark": 2000}
PREPARED_MARKETPLACES = ("ebay", "facebook", "mercari", "vinted", "offerup", "poshmark", "etsy", "depop", "whatnot")
INTERNAL_WORKFLOW_TAGS = {
    "amazon_vine",
    "google_photos",
    "google_photos_album",
    "review_required",
    "draft_preview_ready",
    "needs_review",
    "needs_attention",
    "processing",
    "ready_to_publish",
}


def _customer_facing_tags(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple, set)):
        return []
    return [
        text
        for value in values
        if (text := str(value or "").strip())
        and text.casefold().replace("-", "_").replace(" ", "_") not in INTERNAL_WORKFLOW_TAGS
    ]


def _condense_description(text: str, limit: int = 1000) -> str:
    """Condense by complete sentences/sections, never by a blind substring."""
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    sentences = [part.strip() for part in __import__("re").split(r"(?<=[.!?])\s+", clean) if part.strip()]
    selected: list[str] = []
    for sentence in sentences:
        candidate = " ".join([*selected, sentence])
        if len(candidate) > limit:
            break
        selected.append(sentence)
    result = " ".join(selected).strip()
    if not result and clean:
        words: list[str] = []
        for word in clean.split():
            candidate = " ".join([*words, word])
            if len(candidate) > limit:
                break
            words.append(word)
        result = " ".join(words)
    if len(result) < min(320, limit) and result != clean:
        # Preserve the most useful tail sections when the opening is unusually
        # long, still respecting sentence boundaries.
        for sentence in reversed(sentences):
            candidate = " ".join([sentence, *selected])
            if len(candidate) <= limit:
                result = candidate
    return result[:limit].rstrip(" ,;:-")


def marketplace_description_variants(listing: Listing) -> dict[str, str]:
    """Return canonical and channel-specific copy without mutating the listing."""
    canonical = str(getattr(listing, "canonical_description", None) or listing.description or "").strip()
    safe, _ = sanitize_customer_description(canonical)
    stored = getattr(listing, "marketplace_descriptions", None)
    stored = stored if isinstance(stored, dict) else {}
    # Keep a rich master while giving long-form destinations a small amount of
    # channel context.  This avoids the old failure mode where every adapter
    # received the Mercari-condensed copy (or an identical opaque blob).
    # Channel adapters may format the same verified facts differently, but a
    # marketplace name is not product copy.  Keep generated long-form
    # descriptions natural and leave explicit operator variants untouched.
    ebay = safe
    facebook = safe
    return {
        "canonical": safe,
        "ebay": str(stored.get("ebay") or ebay).strip(),
        "facebook": str(stored.get("facebook") or facebook).strip(),
        "mercari": _condense_description(str(stored.get("mercari") or safe), 1000),
        "poshmark": _condense_description(str(stored.get("poshmark") or safe), 2000),
        "vinted": _condense_description(str(stored.get("vinted") or safe), 1000),
    }


def apply_generated_marketplace_drafts(listing: Listing, drafts: dict[str, Any] | None) -> None:
    """Persist validated generator output without touching human variants.

    Listing AI already produces destination-aware drafts.  Older callers only
    copied the canonical description and silently discarded those variants,
    which made every marketplace receive the same text.  This small adapter
    is intentionally provenance-aware and leaves operator-edited destinations
    untouched.
    """
    if not isinstance(drafts, dict):
        return
    existing = dict(getattr(listing, "marketplace_descriptions", None) or {})
    provenance = dict(existing.get("_provenance") or {}) if isinstance(existing.get("_provenance"), dict) else {}
    marketplace_data = getattr(listing, "marketplace_data", None)
    if isinstance(marketplace_data, dict) and isinstance(marketplace_data.get("marketplace_description_provenance"), dict):
        provenance.update({str(k): str(v) for k, v in marketplace_data["marketplace_description_provenance"].items() if str(k).strip()})
    for channel, draft in drafts.items():
        channel_name = str(channel).strip().lower()
        if channel_name not in {"ebay", "facebook", "mercari", "poshmark", "vinted"} or provenance.get(channel_name) == "operator_edited":
            continue
        value = draft.get("description") if isinstance(draft, dict) else draft
        value = " ".join(str(value or "").split()).strip()
        if not value:
            continue
        limit = MARKETPLACE_DESCRIPTION_LIMITS.get(channel_name)
        existing[channel_name] = _condense_description(value, limit) if limit else value
        provenance[channel_name] = "generated"
    if provenance:
        existing["_provenance"] = provenance
    listing.marketplace_descriptions = existing


def persist_marketplace_description_variants(listing: Listing, *, regenerate_generated: bool = False) -> dict[str, str]:
    """Materialize channel copy while preserving explicit operator overrides.

    ``regenerate_generated`` is used by controlled enrichment/reprocessing. A
    variant marked ``operator_edited`` is never replaced; unmarked legacy
    variants are treated as generated during that explicit refresh.
    """
    existing = getattr(listing, "marketplace_descriptions", None)
    existing = existing if isinstance(existing, dict) else {}
    provenance = dict(existing.get("_provenance") or {}) if isinstance(existing.get("_provenance"), dict) else {}
    marketplace_data = getattr(listing, "marketplace_data", None)
    if isinstance(marketplace_data, dict) and isinstance(marketplace_data.get("marketplace_description_provenance"), dict):
        provenance.update({str(key): str(value) for key, value in marketplace_data["marketplace_description_provenance"].items() if str(key).strip()})
    if regenerate_generated:
        # Recompute from canonical copy, not from the stale stored generated
        # variants returned by marketplace_description_variants(). Explicit
        # operator-edited channels are preserved below by their provenance.
        canonical_only = Listing(
            canonical_description=getattr(listing, "canonical_description", None),
            description=getattr(listing, "description", None),
            marketplace_descriptions={},
        )
        variants = marketplace_description_variants(canonical_only)
    else:
        variants = marketplace_description_variants(listing)
    rendered = dict(existing)
    rendered.pop("_provenance", None)
    for channel, value in (
        ("ebay", variants["ebay"]),
        ("facebook", variants["facebook"]),
        ("mercari", variants["mercari"]),
        ("poshmark", variants["poshmark"]),
        ("vinted", variants["vinted"]),
    ):
        if provenance.get(channel) == "operator_edited":
            continue
        if regenerate_generated or not rendered.get(channel):
            rendered[channel] = value
            provenance[channel] = "generated"
    if provenance:
        rendered["_provenance"] = provenance
    listing.marketplace_descriptions = rendered
    return {"canonical": variants["canonical"], **{key: str(value or "") for key, value in rendered.items()}}


def _trim_to_word_limit(value: str | None, limit: int) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    words = text.split(" ")
    if len(words) <= limit:
        return text
    return " ".join(words[:limit]).strip()


def _price(listing: Listing) -> float | None:
    # estimated_value may be acquisition/ETV/AI reference data, never a sell ask.
    for value in (listing.listing_price, listing.suggested_price, listing.buy_it_now_price):
        try:
            amount = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if amount > 0:
            return amount
    return None


def _marketplace_override(listing: Listing, marketplace: str, field: str, fallback: Any = None) -> Any:
    data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
    overrides = data.get("marketplace_overrides") if isinstance(data.get("marketplace_overrides"), dict) else {}
    market = overrides.get(str(marketplace).lower()) if isinstance(overrides.get(str(marketplace).lower()), dict) else {}
    value = market.get(field)
    return fallback if value in (None, "") else value


def _confirmed_category_mapping(listing: Listing, marketplace: str) -> dict[str, Any]:
    data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
    mappings = data.get("marketplace_category_mappings") if isinstance(data.get("marketplace_category_mappings"), dict) else {}
    mapping = mappings.get(str(marketplace).lower())
    if not isinstance(mapping, dict):
        return {}
    if (mapping.get("verification_status") != "operator_confirmed"
            or mapping.get("terminal_status") != "terminal"
            or mapping.get("publishability_status") != "publishable"
            or mapping.get("staleness_status") != "fresh"):
        return {}
    return mapping


def _marketplace_item_specifics(listing: Listing, marketplace: str, fallback: dict[str, Any]) -> dict[str, Any]:
    """Apply destination-specific item-specific overrides without mutating canonical facts."""
    override = _marketplace_override(listing, marketplace, "item_specifics")
    return dict(override) if isinstance(override, dict) else dict(fallback)


def _destination_shipping(listing: Listing, marketplace: str, fallback: dict[str, Any]) -> dict[str, Any]:
    """Merge a destination shipping override over canonical shipping settings."""
    override = _marketplace_override(listing, marketplace, "shipping")
    result = {**fallback, **(override if isinstance(override, dict) else {})}
    # These fixed-price tiers are PosterPro's eBay seller policies.  Do not
    # rewrite another marketplace's shipping terms based on the eBay price.
    if str(marketplace or "").lower() != "ebay":
        return result
    destination_price = _marketplace_override(listing, marketplace, "price", _price(listing))
    try:
        amount = float(destination_price) if destination_price not in (None, "") else None
    except (TypeError, ValueError, OverflowError):
        amount = None
    tier_settings = listing.marketplace_data.get("ebay_shipping_policy_settings") if isinstance(listing.marketplace_data, dict) else None
    if not isinstance(tier_settings, dict):
        user_settings = getattr(getattr(listing, "user", None), "settings_json", None)
        tier_settings = user_settings.get("ebay_marketplace_policy_settings") if isinstance(user_settings, dict) else None
    selected_policy = ebay_fulfillment_policy_for_price(amount, tier_settings if isinstance(tier_settings, dict) else None)
    tier_ids = {}
    if isinstance(tier_settings, dict):
        from app.services.shipping_profitability_policy import ebay_price_tier_policy_ids
        tier_ids = ebay_price_tier_policy_ids(tier_settings)
        try:
            result["handling_time_days"] = max(0, min(30, int(tier_settings.get("handling_time_days", result.get("handling_time_days") or 4))))
        except (TypeError, ValueError):
            result["handling_time_days"] = 4
    if amount is not None and 0 < amount < 25:
        result.update({"mode": "flat", "shipping_charge_mode": "flat", "rate_type": "flat", "shipping_payer": "buyer", "buyer_pays_shipping": True, "free_shipping": False, "shipping_cost": float((tier_settings or {}).get("buyer_paid_flat_amount") or 8.0), "domestic_service": str((tier_settings or {}).get("shipping_service_code") or "USPSParcel"), "shipping_service": str((tier_settings or {}).get("shipping_service_code") or "USPSParcel"), "fulfillment_policy_id": selected_policy, "price_tier_policy_ids": tier_ids, "shipping_policy_enforced": bool(selected_policy)})
    elif amount is not None and amount >= 25:
        result.update({"mode": "included", "shipping_charge_mode": "included", "rate_type": "policy", "shipping_payer": "seller", "buyer_pays_shipping": False, "free_shipping": True, "fulfillment_policy_id": selected_policy, "price_tier_policy_ids": tier_ids, "domestic_service": str((tier_settings or {}).get("shipping_service_code") or "USPSParcel"), "shipping_service": str((tier_settings or {}).get("shipping_service_code") or "USPSParcel"), "shipping_policy_enforced": bool(selected_policy)})
    elif amount is None or amount <= 0:
        result.update({"mode": "setup_required", "shipping_charge_mode": "setup_required", "free_shipping": None, "buyer_pays_shipping": None, "shipping_cost": None, "fulfillment_policy_id": None, "shipping_policy_blocker": "A valid positive price is required before selecting a shipping policy."})
    return result


def _specific(item_specifics: dict[str, Any], *names: str) -> Any:
    """Read known canonical specifics without inventing destination values."""
    normalized = {str(key).strip().casefold().replace("_", " "): value for key, value in item_specifics.items()}
    for name in names:
        value = normalized.get(name.casefold().replace("_", " "))
        if value not in (None, "", []):
            return value
    return None


def _canonical_marketplace_images(listing: Listing, marketplace: str | None = None) -> list[str]:
    """Resolve normalized canonical media in its persisted order, then legacy URLs.

    The Timeline primary-photo selection is materialized as display_order zero.
    Rejected, internal reference, deleted, and Slate assets are excluded.
    Verified exact-product catalog images may be included in draft previews for
    assisted marketplaces; eBay additionally requires approval and verified
    redistribution authorization.
    """
    from app.services.ebay_service import _to_public_image_url
    from app.services.listing_review import classify_listing_image, is_verified_amazon_vine_source

    result: list[str] = []
    rows = list(getattr(listing, "listing_images", None) or [])
    rows.sort(key=lambda row: (int(row.get("display_order") or 0), str(row.get("storage_path") or row.get("url") or "")) if isinstance(row, dict) else (10**9, ""))
    for row in rows:
        if not isinstance(row, dict):
            continue
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        role = str(row.get("timeline_role") or metadata.get("timeline_role") or "").upper()
        if (
            row.get("timeline_deleted")
            or row.get("is_slate")
            or metadata.get("timeline_deleted")
            or metadata.get("is_slate")
            or role in {"HEAD", "TAIL", "SLATE"}
            or str(row.get("operator_state") or "").lower() == "rejected"
        ):
            continue
        image_class = classify_listing_image(
            row,
            source_type="amazon_vine" if is_verified_amazon_vine_source(listing=listing) else getattr(listing, "source_type", None),
            source_metadata=(getattr(listing, "source_metadata", None) or {}),
            condition=(getattr(listing, "condition", None) or ((getattr(listing, "condition_data", None) or {}).get("condition"))),
        )
        if marketplace == "ebay":
            eligible = image_class["ebay_eligible"]
        else:
            exact_product = metadata.get("trusted_catalog_match") is True or metadata.get("exact_product_match_verified") is True
            eligible = image_class["seller_photographed"] or (image_class["kind"] in {"catalog", "manufacturer"} and exact_product)
        if not eligible:
            continue
        candidate = str(row.get("storage_path") or row.get("url") or row.get("local_path") or "").strip()
        resolved = _to_public_image_url(candidate) if candidate else ""
        if resolved and resolved not in result:
            result.append(resolved)
    if not result:
        for candidate in (listing.image_urls or []) if not getattr(listing, "listing_images", None) and str(getattr(listing, "source_type", "") or "").lower() != "amazon_vine" else []:
            resolved = _to_public_image_url(str(candidate or "").strip())
            if resolved and resolved not in result:
                result.append(resolved)
    return result


def _shared_payload(listing: Listing, marketplace: str | None = None) -> dict[str, Any]:
    marketplace_shipping = ((listing.marketplace_data or {}).get("shipping") or {}) if isinstance(listing.marketplace_data, dict) else {}
    shipping_profile = listing.shipping_profile if isinstance(listing.shipping_profile, dict) else {}
    shipping = {
        "mode": shipping_profile.get("shipping_charge_mode"),
        "free_shipping": shipping_profile.get("free_shipping"),
        "buyer_pays_shipping": shipping_profile.get("buyer_pays_shipping"),
        **shipping_profile,
        **marketplace_shipping,
    }
    price = _price(listing)
    variants = marketplace_description_variants(listing)
    customer_description, removed_internal = sanitize_customer_description(variants["canonical"])
    specifics = listing.item_specifics if isinstance(listing.item_specifics, dict) else {}
    source_metadata = listing.source_metadata if isinstance(listing.source_metadata, dict) else {}
    return {
        "title": listing.title,
        "description": customer_description,
        "description_variants": variants,
        "description_sanitized": bool(removed_internal),
        "price": price,
        "condition": listing.condition,
        "quantity": listing.quantity,
        # A canonical eBay category ID is not a valid taxonomy value on other
        # marketplaces. Their adapters receive a semantic classification hint
        # only and must resolve their own destination category.
        "category": listing.category_suggestion or (listing.item_specifics or {}).get("Type"),
        "item_specifics": specifics,
        "brand": _specific(specifics, "Brand"),
        "size": _specific(specifics, "Size", "Apparel Size"),
        "color": _specific(specifics, "Color", "Colour"),
        "material": _specific(specifics, "Material", "Materials"),
        "dimensions": {
            key: _specific(specifics, key)
            for key in ("Dimensions", "Item Length", "Item Width", "Item Height")
            if _specific(specifics, key) not in (None, "", [])
        },
        "weight": _specific(specifics, "Item Weight", "Weight", "Shipping Weight"),
        "sku": source_metadata.get("sku") or (listing.marketplace_data or {}).get("sku"),
        "inventory_id": source_metadata.get("inventory_id") or str(listing.id),
        # Workflow/source labels are operational metadata, never buyer tags.
        "tags": _customer_facing_tags(listing.tags),
        "image_urls": _canonical_marketplace_images(listing, marketplace),
        "shipping": {
            "mode": shipping.get("mode"),
            "domestic_service": shipping.get("domestic_service"),
            "handling_time_days": shipping.get("handling_time_days"),
            "free_shipping": shipping.get("free_shipping"),
            "buyer_pays_shipping": shipping.get("buyer_pays_shipping"),
            "international_enabled": shipping.get("international_enabled"),
            "local_pickup_enabled": shipping.get("local_pickup_enabled"),
            "location": shipping.get("location"),
            "postal_code": shipping.get("postal_code"),
            "parcel_size": shipping.get("parcel_size"),
            "parcel_weight": shipping.get("parcel_weight"),
            "shipping_payer": shipping.get("shipping_payer"),
            "shipping_method": shipping.get("shipping_method"),
            # Preserve the verified, account-scoped tier mapping through this
            # normalized payload. The eBay adapter needs it to select the
            # existing policy again when price changes.
            "fulfillment_policy_id": shipping.get("fulfillment_policy_id"),
            "price_tier_policy_ids": shipping.get("price_tier_policy_ids"),
        },
    }


def _facebook_image_urls(image_urls: list[str]) -> list[str]:
    cleaned = [str(url).strip() for url in (image_urls or []) if str(url).strip()]
    if not cleaned:
        return []
    preferred = [url for url in cleaned if not url.lower().endswith(".webp")]
    active = preferred or cleaned
    return active[:8]


def build_marketplace_payload(listing: Listing, marketplace: str) -> dict[str, Any]:
    market = marketplace.lower()
    shared = _shared_payload(listing, market)
    shipping = shared["shipping"]

    if market == "ebay":
        marketplace_data = listing.marketplace_data if isinstance(listing.marketplace_data, dict) else {}
        destination_specifics = _marketplace_item_specifics(listing, market, shared["item_specifics"])
        destination_shipping = _destination_shipping(listing, market, shipping)
        confirmed_category = _confirmed_category_mapping(listing, market)
        return {
            "marketplace": market,
            "title": _marketplace_override(listing, market, "title", shared["title"]),
            "description": _marketplace_override(listing, market, "description", shared["description_variants"]["ebay"]),
            "price": _marketplace_override(listing, market, "price", shared["price"]),
            "condition": _marketplace_override(listing, market, "condition", shared["condition"]),
            "quantity": shared["quantity"],
            # Category edits are destination-scoped. Older mutation plans use
            # ``category`` while newer callers may provide ``category_id``;
            # accept both without ever replacing the canonical category.
            "category_id": _marketplace_override(
                listing,
                market,
                "category_id",
                _marketplace_override(
                    listing, market, "category",
                    confirmed_category.get("category_id") or listing.category_id,
                ),
            ),
            "item_specifics": destination_specifics,
            "brand": shared["brand"],
            "size": shared["size"],
            "color": shared["color"],
            "material": shared["material"],
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "sku": shared["sku"],
            "inventory_id": shared["inventory_id"],
            "item_specifics_provenance": marketplace_data.get("ebay_item_specifics_provenance") or {},
            "item_specifics_approximate": marketplace_data.get("ebay_item_specifics_approximate") or [],
            "image_urls": shared["image_urls"],
            "shipping_policy": {
                "fulfillment_policy_id": destination_shipping.get("fulfillment_policy_id"),
                "price_tier_policy_ids": destination_shipping.get("price_tier_policy_ids"),
                "mode": destination_shipping.get("mode"),
                "service": destination_shipping.get("domestic_service"),
                "free_shipping": destination_shipping.get("free_shipping"),
                "buyer_pays_shipping": destination_shipping.get("buyer_pays_shipping"),
                "shipping_cost": destination_shipping.get("shipping_cost"),
                "handling_time_days": destination_shipping.get("handling_time_days"),
                "international_enabled": destination_shipping.get("international_enabled"),
            },
        }

    if market == "facebook":
        from app.services.facebook_category_resolver import resolve_facebook_category

        meetup_notes = (((listing.marketplace_data or {}).get("shipping") or {}).get("facebook_meetup_notes"))
        destination_specifics = _marketplace_item_specifics(listing, market, shared["item_specifics"])
        destination_shipping = _destination_shipping(listing, market, shipping)
        # Account preferences are injected by the extension job builder where
        # the User record is available.  The mapper remains conservative by
        # default, and the preflight repeats this decision with preferences.
        category_decision = resolve_facebook_category(listing)
        confirmed_mapping = _confirmed_category_mapping(listing, market)
        # Facebook CREATE must receive the sanitized canonical description.
        # The stored `marketplace_descriptions.facebook` value may be an old
        # generated/condensed variant; it is not the authoritative source of
        # truth for this destination. An explicit destination override remains
        # supported, but absent that, use the canonical master copy.
        canonical_description_source = (
            "canonical_description"
            if str(getattr(listing, "canonical_description", None) or "").strip()
            else "description_legacy_fallback"
        )
        return {
            "marketplace": market,
            "title": _marketplace_override(listing, market, "title", shared["title"]),
            "description": _marketplace_override(listing, market, "description", shared["description"]),
            "description_source": canonical_description_source,
            "price": _marketplace_override(listing, market, "price", shared["price"]),
            "condition": _marketplace_override(listing, market, "condition", shared["condition"]),
            "availability": "in stock" if (shared["quantity"] or 0) > 0 else "out of stock",
            "delivery_method": "local_pickup" if destination_shipping.get("local_pickup_enabled") else "shipping",
            "shipping": {
                "mode": destination_shipping.get("mode"),
                "buyer_pays_shipping": destination_shipping.get("buyer_pays_shipping"),
                "shipping_payer": destination_shipping.get("shipping_payer"),
                "free_shipping": destination_shipping.get("free_shipping"),
                "domestic_service": destination_shipping.get("domestic_service"),
            },
            "meetup_notes": meetup_notes,
            "image_urls": _facebook_image_urls(shared["image_urls"]),
            # Keep the operator's canonical semantic category hint available
            # to the assisted workflow when Facebook cannot resolve a native
            # leaf.  The native value remains separate below and preflight
            # still blocks submission until Facebook's required category is
            # resolved; this does not fabricate a Facebook category.
            "category_hint": _marketplace_override(
                listing, market, "category", category_decision.category or shared["category"]
            ),
            "facebook_category": category_decision.category,
            "facebook_category_id": confirmed_mapping.get("category_id"),
            "marketplace_category_mapping": confirmed_mapping or None,
            "category_source": category_decision.source,
            "category_confidence": category_decision.confidence,
            "category_supports_shipping": category_decision.supports_shipping,
            "brand": _specific(destination_specifics, "Brand") or shared["brand"],
            "size": _specific(destination_specifics, "Size", "Apparel Size") or shared["size"],
            "color": _specific(destination_specifics, "Color", "Colour") or shared["color"],
            "material": _specific(destination_specifics, "Material", "Materials") or shared["material"],
            "item_specifics": destination_specifics,
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "location": destination_shipping.get("location") or destination_shipping.get("postal_code"),
        }

    if market == "etsy":
        return {
            "marketplace": market,
            "title": shared["title"],
            "description": shared["description_variants"].get("etsy") or shared["description"],
            "price": shared["price"],
            "quantity": shared["quantity"],
            "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
            "item_specifics": shared["item_specifics"],
            "brand": shared["brand"],
            "size": shared["size"],
            "color": shared["color"],
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "image_urls": shared["image_urls"],
            "shipping_profile": {
                "mode": shipping.get("mode") or "flat",
                "domestic_service": shipping.get("domestic_service"),
                "handling_time_days": shipping.get("handling_time_days"),
                "free_shipping": shipping.get("free_shipping"),
            },
            "materials": [value for value in [_specific(shared["item_specifics"], "Material", "Materials")] if value][:10],
            # Etsy's required maker/age classifications are not inferred from
            # a resale listing. Leave them absent until truthful marketplace-
            # specific values have been supplied.
            "who_made": _specific(shared["item_specifics"], "Who Made"),
            "when_made": _specific(shared["item_specifics"], "When Made"),
        }

    if market == "mercari":
        destination_specifics = _marketplace_item_specifics(listing, market, shared["item_specifics"])
        destination_shipping = _destination_shipping(listing, market, shipping)
        category_mapping = _confirmed_category_mapping(listing, market)
        shipping_profile = listing.shipping_profile if isinstance(listing.shipping_profile, dict) else {}
        mercari_preparation = shipping_profile.get("mercari") if isinstance(shipping_profile.get("mercari"), dict) else {}
        prepared_category_path = str(mercari_preparation.get("category_path") or "").strip() or None
        category_hint = (
            category_mapping.get("category_path")
            or prepared_category_path
            or _marketplace_override(listing, market, "category", shared["category"])
        )
        return {
            "marketplace": market,
            "title": _marketplace_override(listing, market, "title", shared["title"]),
            "description": _marketplace_override(listing, market, "description", shared["description_variants"]["mercari"]),
            "price": _marketplace_override(listing, market, "price", shared["price"]),
            "condition": _marketplace_override(listing, market, "condition", shared["condition"]),
            "category_hint": category_hint,
            # A manually selected reference from Mercari's spreadsheet taxonomy
            # is useful to prepare the live form, but its ID namespace is not
            # the browser form's ID namespace. Keep this evidence separate
            # from a current, publishable category mapping.
            "category_preparation": ({
                "category_path": prepared_category_path,
                "reference_category_id": mercari_preparation.get("category_id") or None,
                "category_key": mercari_preparation.get("category_key") or None,
                "source_namespace": mercari_preparation.get("category_source_namespace") or None,
                "taxonomy_version_id": mercari_preparation.get("category_version_id") or None,
                "reference_verification_status": mercari_preparation.get("category_status") or "unverified",
                "live_form_confirmation_required": True,
            } if prepared_category_path else None),
            **({
                "category_id": category_mapping.get("category_id"),
                "category_path": category_mapping.get("category_path"),
            } if category_mapping else {}),
            "marketplace_category_mapping": category_mapping or None,
            "brand": _specific(destination_specifics, "Brand") or shared["brand"],
            "size": _specific(destination_specifics, "Size", "Apparel Size") or shared["size"],
            "color": _specific(destination_specifics, "Color", "Colour") or shared["color"],
            "material": _specific(destination_specifics, "Material", "Materials") or shared["material"],
            "item_specifics": destination_specifics,
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "quantity": shared["quantity"],
            "inventory_id": shared["inventory_id"],
            "image_urls": shared["image_urls"],
            "shipping": {
                "prepaid": not bool(destination_shipping.get("buyer_pays_shipping")) if destination_shipping.get("buyer_pays_shipping") is not None else destination_shipping.get("free_shipping"),
                "buyer_pays_shipping": destination_shipping.get("buyer_pays_shipping"),
                "free_shipping": destination_shipping.get("free_shipping"),
                "mode": destination_shipping.get("mode"),
                "local_pickup_enabled": destination_shipping.get("local_pickup_enabled"),
                "shipping_payer": destination_shipping.get("shipping_payer"),
                "shipping_method": destination_shipping.get("shipping_method"),
                "parcel_size": destination_shipping.get("parcel_size"),
                "parcel_weight": destination_shipping.get("parcel_weight") or shared["weight"],
            },
        }

    if market == "poshmark":
        return {
            "marketplace": market,
            "title": shared["title"],
            "description": _marketplace_override(listing, market, "description", shared["description_variants"]["poshmark"]),
            "listing_price": shared["price"],
            "size": shared["size"],
            "brand": shared["brand"],
            "color": shared["color"],
            "material": shared["material"],
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "shipping": {
                "parcel_weight": shared["weight"],
                "parcel_size": shipping.get("parcel_size"),
                "shipping_payer": shipping.get("shipping_payer"),
            },
            "quantity": shared["quantity"],
            "original_price": (shared["item_specifics"] or {}).get("Original Price"),
            "subcategory_hint": _specific(shared["item_specifics"], "Subcategory", "Department"),
            "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
            "condition": shared["condition"],
            "image_urls": shared["image_urls"],
        }

    if market == "depop":
        return {
            "marketplace": market,
            "title": shared["title"],
            "description": shared["description"],
            "price": shared["price"],
            "brand": shared["brand"],
            "size": shared["size"],
            "color": shared["color"],
            "material": shared["material"],
            "dimensions": shared["dimensions"],
            "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
            "condition": shared["condition"],
            "image_urls": shared["image_urls"],
            "hashtags": shared["tags"][:5],
        }

    if market == "whatnot":
        return {
            "marketplace": market,
            "title": shared["title"],
            "description": shared["description"],
            "starting_bid": shared["price"],
            "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
            "condition": shared["condition"],
            "quantity": shared["quantity"],
            "image_urls": shared["image_urls"],
            "live_sale_ready": True,
        }

    if market == "vinted":
        return {
            "marketplace": market,
            "title": shared["title"],
            "description": _marketplace_override(listing, market, "description", shared["description_variants"]["vinted"]),
            "price": shared["price"],
            "brand": shared["brand"],
            "size": shared["size"],
            "color": shared["color"],
            "material": shared["material"],
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "condition": shared["condition"],
            "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
            "image_urls": shared["image_urls"],
            "shipping": {
                "domestic_service": shipping.get("domestic_service"),
                "international_enabled": shipping.get("international_enabled"),
                "parcel_size": shipping.get("parcel_size"),
                "parcel_weight": shipping.get("parcel_weight") or shared["weight"],
            },
        }

    if market == "offerup":
        return {
            "marketplace": market,
            "title": shared["title"],
            "description": shared["description"],
            "price": shared["price"],
            "condition": shared["condition"],
            "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
            "location": shipping.get("location") or shipping.get("postal_code"),
            "brand": shared["brand"],
            "size": shared["size"],
            "color": shared["color"],
            "material": shared["material"],
            "dimensions": shared["dimensions"],
            "weight": shared["weight"],
            "shipping": {
                "enabled": bool(shipping.get("free_shipping") or shipping.get("mode")),
                "local_pickup_enabled": shipping.get("local_pickup_enabled"),
                "shipping_payer": shipping.get("shipping_payer"),
                "parcel_size": shipping.get("parcel_size"),
                "parcel_weight": shipping.get("parcel_weight") or shared["weight"],
            },
            "image_urls": shared["image_urls"],
        }

    return {
        "marketplace": market,
        "headline": shared["title"],
        "description": shared["description"],
        "price": shared["price"],
        "condition": shared["condition"],
        "quantity": shared["quantity"],
        "category_hint": _marketplace_override(listing, market, "category", shared["category"]),
        "item_specifics": shared["item_specifics"],
        "image_urls": shared["image_urls"],
        "shipping": shipping,
    }


def build_marketplace_draft_previews(listing: Listing, marketplaces: tuple[str, ...] = PREPARED_MARKETPLACES) -> dict[str, dict[str, Any]]:
    """Build destination payloads for every supported channel without requiring connection.

    These are local, persisted preparation artifacts—not publish attempts.  A
    disconnected marketplace must still receive its category hint/override,
    destination copy, specifics, shipping, and images so connecting it later
    does not require rebuilding the product draft.
    """
    return {market: build_marketplace_payload(listing, market) for market in marketplaces}


def destination_category_snapshot(listing: Listing, marketplaces: tuple[str, ...] = PREPARED_MARKETPLACES) -> dict[str, dict[str, Any]]:
    """Return the locally resolved category data for each destination."""
    previews = build_marketplace_draft_previews(listing, marketplaces)
    result: dict[str, dict[str, Any]] = {}
    for market, payload in previews.items():
        category_id = payload.get("category_id") if market == "ebay" else None
        category = category_id or payload.get("category_hint") or payload.get("category") or ""
        result[market] = {
            "value": category,
            "category_id": str(category_id).strip() if category_id not in (None, "") else None,
            "path": str(category).strip() if category else None,
            "status": "prepared" if category else "missing",
            "source": "destination_override" if category_id else "canonical_semantic_category",
            "connection_required": False,
        }
    return result


def normalize_import_payload(*, source_marketplace: str, payload: dict[str, Any]) -> dict[str, Any]:
    item = payload.get("listing") if isinstance(payload.get("listing"), dict) else payload
    images = item.get("image_urls") or item.get("images") or item.get("photos") or []
    if not isinstance(images, list):
        images = []
    item_specifics = item.get("item_specifics") or item.get("attributes") or {}
    if not isinstance(item_specifics, dict):
        item_specifics = {}
    tags = item.get("tags") or item.get("keywords") or []
    if not isinstance(tags, list):
        tags = []
    remote_listing_id = (
        item.get("marketplace_listing_id")
        or item.get("listing_id")
        or item.get("external_listing_id")
        or item.get("item_id")
        or item.get("legacy_item_id")
    )
    remote_status = item.get("remote_status") or item.get("listing_status") or item.get("status")

    return {
        "title": item.get("title") or item.get("headline") or "",
        "description": item.get("description") or item.get("details") or "",
        "category_id": item.get("category_id") or item.get("category") or "",
        "condition": item.get("condition") or "",
        "listing_price": item.get("listing_price") or item.get("price"),
        "quantity": item.get("quantity") or 1,
        "image_urls": [str(url).strip() for url in images if str(url).strip()],
        "item_specifics": item_specifics,
        "tags": [str(tag).strip() for tag in tags if str(tag).strip()],
        "source_marketplace": source_marketplace.lower(),
        "remote_listing_id": str(remote_listing_id).strip() if remote_listing_id not in (None, "") else None,
        "remote_url": str(item.get("source_url") or item.get("url") or item.get("listing_url") or "").strip() or None,
        "remote_status": str(remote_status).strip().lower() if remote_status not in (None, "") else None,
    }


def approved_payload_matches_listing(approved_payload: dict[str, Any], current_payload: dict[str, Any]) -> bool:
    """Allow only the legacy eBay shipping projection shape to differ."""
    if not isinstance(approved_payload, dict) or not isinstance(current_payload, dict):
        return False
    approved = dict(approved_payload)
    current = dict(current_payload)
    approved.pop("shipping_policy", None)
    current.pop("shipping_policy", None)
    return approved == current
