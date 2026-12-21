from __future__ import annotations

import html as html_lib
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import Image, ProductMediaCache
from app.services.storage import LocalStorage
from app.services.image_quality import PRIME_LOGO_SHA256, PRIME_LOGO_URL_PART, fetch_candidate_image, filter_known_placeholders, is_suspected_non_product_asset, merge_gallery_candidates, validate_image_file


_AMAZON_HTML_MAX_BYTES = 4 * 1024 * 1024
_AMAZON_HTML_DEADLINE_SECONDS = 20.0
_MAX_AUTOMATIC_MEDIA_ATTEMPTS = 5
_PERMANENT_MEDIA_ERRORS = {
    "manual_only", "http_403", "http_404", "product_image_metadata_not_found",
    "no_images_found", "no_images_saved", "blocked",
}


def _fetch_amazon_html(url: str, headers: dict[str, str]) -> tuple[int, str]:
    """Fetch a bounded Amazon page without allowing a streaming response to hang a worker.

    A scalar httpx timeout only limits individual socket reads.  Amazon (or an
    intermediary) can keep sending tiny chunks indefinitely, which previously
    left Vine batch enrichment stuck inside one ASIN request.  Enforce both
    per-read and total response deadlines and cap the body retained for parsing.
    """
    timeout = httpx.Timeout(connect=5.0, read=5.0, write=5.0, pool=5.0)
    started = time.monotonic()
    chunks: list[bytes] = []
    total = 0
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        # Keep lightweight test/provider doubles compatible with the bounded
        # production path while real clients use streaming below.
        if not hasattr(client, "stream"):
            response = client.get(url)
            return response.status_code, str(getattr(response, "text", ""))
        with client.stream("GET", url) as response:
            for chunk in response.iter_bytes():
                if time.monotonic() - started > _AMAZON_HTML_DEADLINE_SECONDS:
                    raise TimeoutError("amazon_page_deadline_exceeded")
                total += len(chunk)
                if total > _AMAZON_HTML_MAX_BYTES:
                    raise ValueError("amazon_page_too_large")
                chunks.append(chunk)
            return response.status_code, b"".join(chunks).decode("utf-8", errors="replace")


def _extract_json_ld_blocks(html: str) -> list[dict]:
    matches = re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, flags=re.IGNORECASE | re.DOTALL)
    parsed_blocks: list[dict] = []
    for raw in matches:
        try:
            payload = json.loads(raw.strip())
        except json.JSONDecodeError:
            continue
        blocks = payload if isinstance(payload, list) else [payload]
        for block in blocks:
            if isinstance(block, dict):
                parsed_blocks.append(block)
    return parsed_blocks


def _extract_json_ld_images(html: str) -> list[str]:
    urls: list[str] = []
    for block in _extract_json_ld_blocks(html):
        raw_type = block.get("@type")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if not any("product" in str(value or "").lower() for value in types):
            continue
        image = block.get("image")
        if isinstance(image, list):
            urls.extend(str(item) for item in image if item)
        elif isinstance(image, str):
            urls.append(image)
    return urls


def _extract_amazon_product_images(html: str) -> list[str]:
    """Collect images from Amazon's product-image widget and page metadata.

    Amazon commonly puts the real gallery in ``data-a-dynamic-image`` on the
    landing image instead of JSON-LD/og:image. Earlier extraction ignored that
    widget and incorrectly cached an empty gallery for otherwise accessible
    products.
    """
    # JSON-LD Product.image is meaningful catalog evidence. Page-wide OG image
    # metadata is not: Amazon pages can advertise a Prime logo or promotional
    # graphic there, which caused the historical one-image gallery regression.
    candidates = [*_extract_json_ld_images(html)]
    # Restrict image-widget attributes to the primary product image region so
    # recommendation cards are not mistaken for this ASIN's gallery.
    marker = re.search(r'(?:id=["\'](?:landingImage|imgTagWrapperId|main-image|imageBlock)["\']|data-a-dynamic-image=)', html, flags=re.I)
    region = html[max(0, marker.start() - 2000):min(len(html), marker.start() + 30000)] if marker else html[:30000]
    dynamic_attributes = [
        *re.findall(r'data-a-dynamic-image\s*=\s*"([^"]*)"', region, flags=re.I),
        *re.findall(r"data-a-dynamic-image\s*=\s*'([^']*)'", region, flags=re.I),
    ]
    for raw in dynamic_attributes:
        decoded = html_lib.unescape(raw).replace("\\u0026", "&").replace("\\/", "/")
        try:
            payload = json.loads(decoded)
            if isinstance(payload, dict):
                candidates.extend(str(url) for url in payload if isinstance(url, str))
        except (json.JSONDecodeError, TypeError):
            continue
    candidates.extend(re.findall(r'(?:data-old-hires|data-src)=["\']([^"\']+)', region, flags=re.I))
    if marker:
        product_region = region
        for raw in re.findall(r'<img[^>]+src=["\']([^"\']+)', product_region, flags=re.I):
            candidates.append(html_lib.unescape(raw))
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        url = html_lib.unescape(str(value or "")).replace("\\u0026", "&")
        # Page-wide metadata may be a brand graphic (including Amazon's
        # Prime logo), not a product gallery image. Never accept this known
        # promotional asset as product photography.
        if _is_amazon_media_url(url) and PRIME_LOGO_URL_PART not in url.lower() and not is_suspected_non_product_asset(url) and url not in seen:
            seen.add(url)
            cleaned.append(url)
    return cleaned


def _extract_json_ld_descriptions(html: str) -> list[str]:
    descriptions: list[str] = []
    for block in _extract_json_ld_blocks(html):
        description = block.get("description")
        if isinstance(description, str) and description.strip():
            descriptions.append(description.strip())
    return descriptions


def _price_value(text: str) -> float | None:
    cleaned = _clean_text(text)
    match = re.search(r"\$\s*([0-9][0-9,]*(?:\.\d{1,2})?)", cleaned)
    if not match:
        match = re.search(r"\b([0-9][0-9,]*\.\d{1,2})\b", cleaned)
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    return round(value, 2) if value > 0 else None


def _extract_asin_page_offer_price(page_html: str) -> float | None:
    """Read the displayed product offer; ignore unrelated page-wide price JSON."""
    container_ids = (
        "corePriceDisplay_desktop_feature_div",
        "corePrice_feature_div",
        "priceblock_ourprice",
        "priceblock_dealprice",
        "priceblock_saleprice",
    )
    for container_id in container_ids:
        marker = re.search(rf'\bid="{re.escape(container_id)}"', page_html, flags=re.I)
        if not marker:
            continue
        # The primary price widget is small; bounding the scan prevents a
        # later recommendation/add-on card from being mistaken for its offer.
        container = page_html[marker.start():marker.start() + 12000]
        for match in re.finditer(r'<span[^>]+class="[^"]*a-offscreen[^"]*"[^>]*>(.*?)</span>', container, flags=re.I | re.S):
            context = container[max(0, match.start() - 700):match.start()]
            parent_nodes = list(re.finditer(r'<span[^>]+class="([^"]*a-price[^\"]*)"[^>]*>', context, flags=re.I | re.S))
            price_class = parent_nodes[-1].group(1).lower() if parent_nodes else ""
            if "a-text-price" in price_class or "a-text-strike" in price_class:
                continue
            value = _price_value(match.group(1))
            if value is not None:
                return value
        if container_id.startswith("priceblock_"):
            value = _price_value(container[:1000])
            if value is not None:
                return value
    return None


def _clean_text(value: str | None) -> str:
    text = html_lib.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


_DIMENSION_KEY_RE = re.compile(r"(?:item|product|package)?\s*dimensions?(?:\s*l\s*[x×]\s*w(?:\s*[x×]\s*h)?)?", re.I)
_DIMENSION_VALUE_RE = re.compile(
    r"(?P<a>\d+(?:\.\d+)?)\s*(?P<ua>inches|inch|in|\"|cm|mm|ft)?\s*(?:l(?:ength)?\s*)?"
    r"[x×]\s*(?P<b>\d+(?:\.\d+)?)\s*(?P<ub>inches|inch|in|\"|cm|mm|ft)?\s*(?:w(?:idth)?\s*)?"
    r"(?:[x×]\s*(?P<c>\d+(?:\.\d+)?)\s*(?P<uc>inches|inch|in|\"|cm|mm|ft)?\s*(?:h(?:eight)?\s*)?)?",
    re.I,
)


def _normalize_dimension_facts(specifications: dict[str, str]) -> dict:
    """Extract structured product dimensions while preserving raw evidence.

    Amazon uses several labels and spacing/casing variants.  We retain the
    dimension type so package measurements are never silently treated as item
    measurements by downstream marketplace aspect completion.
    """
    for raw_key, raw_value in specifications.items():
        key = _clean_text(raw_key)
        value = _clean_text(raw_value)
        if not value or not _DIMENSION_KEY_RE.search(key) and not re.search(r"\bdimensions?\b", key, re.I):
            continue
        match = _DIMENSION_VALUE_RE.search(value)
        if not match:
            continue
        unit = (match.group("ua") or match.group("ub") or match.group("uc") or "in").lower()
        unit = {"inches": "in", "inch": "in", '"': "in"}.get(unit, unit)
        dimension_type = "package" if re.search(r"\bpackage\b", key, re.I) else ("item" if re.search(r"\bitem\b", key, re.I) else "product")
        result = {
            "length": float(match.group("a")),
            "width": float(match.group("b")),
            "height": float(match.group("c")) if match.group("c") else None,
            "unit": unit,
            "dimension_type": dimension_type,
            "source": "amazon_product_page",
            "raw_text": value[:300],
            "source_key": key[:100],
        }
        return result
    return {}


def _extract_product_description(html: str) -> str | None:
    candidates: list[str] = []
    og_description = re.search(r'<meta\s+property="og:description"\s+content="([^"]+)"', html, flags=re.IGNORECASE)
    if og_description:
        candidates.append(_clean_text(og_description.group(1)))
    candidates.extend(_clean_text(value) for value in _extract_json_ld_descriptions(html))

    section_patterns = [
        r'<div[^>]+id="productDescription"[^>]*>(.*?)</div>',
        r'<div[^>]+id="feature-bullets"[^>]*>(.*?)</div>',
    ]
    for pattern in section_patterns:
        match = re.search(pattern, html, flags=re.IGNORECASE | re.DOTALL)
        if not match:
            continue
        fragment = match.group(1)
        bullets = re.findall(r'<span[^>]*class="a-list-item"[^>]*>(.*?)</span>', fragment, flags=re.IGNORECASE | re.DOTALL)
        if bullets:
            candidates.extend(_clean_text(bullet) for bullet in bullets)
        else:
            candidates.append(_clean_text(fragment))

    cleaned = [candidate for candidate in candidates if candidate]
    if not cleaned:
        return None
    description = "\n".join(dict.fromkeys(cleaned[:8]))
    return description[:1200].strip() or None


def _extract_amazon_product_facts(html: str) -> dict:
    """Extract factual, reusable product-page fields without copying page copy.

    Amazon changes its presentation frequently, so this deliberately accepts
    several stable page/JSON-LD patterns and returns an empty field when a
    value cannot be read.  The caller keeps the source values as provenance and
    writes new listing copy separately.
    """
    title = ""
    title_match = re.search(r'<span[^>]+id="productTitle"[^>]*>(.*?)</span>', html, flags=re.I | re.S)
    if title_match:
        title = _clean_text(title_match.group(1))
    if not title:
        og_title = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html, flags=re.I)
        title = _clean_text(og_title.group(1)) if og_title else ""

    price = _extract_asin_page_offer_price(html)
    region = str(getattr(settings, "amazon_marketplace_region", "US") or "US").strip().upper()
    price_currency = {
        "US": "USD", "CA": "CAD", "MX": "MXN", "BR": "BRL", "UK": "GBP", "GB": "GBP",
        "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR", "NL": "EUR", "SE": "SEK",
        "PL": "PLN", "TR": "TRY", "AE": "AED", "SA": "SAR", "EG": "EGP", "IN": "INR",
        "JP": "JPY", "AU": "AUD", "SG": "SGD",
    }.get(region)

    bullets: list[str] = []
    bullet_block = re.search(r'<div[^>]+id="feature-bullets"[^>]*>(.*?)</div>', html, flags=re.I | re.S)
    if bullet_block:
        for raw in re.findall(r'<span[^>]*class="[^"]*a-list-item[^"]*"[^>]*>(.*?)</span>', bullet_block.group(1), flags=re.I | re.S):
            cleaned = _clean_text(raw)
            if cleaned and cleaned not in bullets:
                bullets.append(cleaned)

    details: dict[str, str] = {}
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', html, flags=re.I | re.S):
        cells = [_clean_text(cell) for cell in re.findall(r'<(?:th|td)[^>]*>(.*?)</(?:th|td)>', row, flags=re.I | re.S)]
        if len(cells) >= 2 and cells[0] and cells[1] and len(cells[0]) < 100:
            details[cells[0]] = cells[1]

    breadcrumbs = [_clean_text(value) for value in re.findall(r'<a[^>]+class="[^"]*a-link-normal[^"]*"[^>]*>(.*?)</a>', html, flags=re.I | re.S)]
    breadcrumbs = [value for value in breadcrumbs if value and len(value) < 100 and not re.search(r'protection|plan|join prime|complete protect|^\d(?:\.\d)?\s', value, re.I)]
    return {
        "title": title[:512],
        "current_price": price,
        "price_source": "asin_product_offer_widget_v2" if price is not None else None,
        "price_currency": price_currency if price is not None else None,
        "price_marketplace_region": region if price is not None else None,
        "feature_bullets": bullets[:12],
        "specifications": details,
        "dimensions": _normalize_dimension_facts(details),
        "breadcrumbs": breadcrumbs[:12],
        "description": _extract_product_description(html),
    }


def _is_amazon_media_url(url: str | None) -> bool:
    parsed = urlparse(str(url or "").strip())
    host = parsed.netloc.lower()
    if not host:
        return False
    return "amazon." in host or host.endswith("amazonaws.com") or "images-amazon.com" in host


class AmazonProductMediaProvider:
    def __init__(self, db: Session, *, owner_user_id: int | None = None):
        self.db = db
        self.storage = LocalStorage()
        self.owner_user_id = owner_user_id

    def get_product_url(self, asin: str, region: str | None = None) -> str:
        suffix = _amazon_domain_suffix(region or settings.amazon_marketplace_region)
        return f"https://www.amazon.{suffix}/dp/{asin}"

    def lookup_by_asin(self, asin: str, *, title_hint: str | None = None, force_refresh: bool = False) -> dict:
        cached = self.db.execute(
            select(ProductMediaCache).where(
                ProductMediaCache.asin == asin,
                ProductMediaCache.marketplace_region == settings.amazon_marketplace_region.upper(),
            )
        ).scalar_one_or_none()
        if cached:
            cached_result = self._filter_cached_gallery(cached)
            if cached_result["gallery_image_urls"] or cached_result.get("rejected_images"):
                if not cached_result["gallery_image_urls"] or cached_result.get("image_quality", {}).get("verdict") == "identity_unverified":
                    self._queue_browser_recovery(asin, title_hint)
                return cached_result

        if cached and cached.fetch_status == "fetched":
            return self._cached_result(cached, status="cached")

        if cached and not force_refresh and not self._automatic_retry_due(cached):
            return self._cached_result(cached)

        if settings.amazon_media_lookup_enabled and settings.amazon_media_page_fallback_enabled:
            return self._lookup_from_product_page(asin, title_hint=title_hint)

        if cached:
            return self._cached_result(cached)

        result = self._cache_result(
            asin,
            product_url=self.get_product_url(asin),
            gallery_image_urls=[],
            local_asset_ids=[],
            primary_image_url=None,
            fetch_status="manual_only",
            fetch_error="manual_only",
            source_provider="manual",
        )
        self._queue_browser_recovery(asin, title_hint)
        return result

    def _queue_browser_recovery(self, asin: str, title_hint: str | None) -> None:
        if not self.owner_user_id:
            return
        from app.services.vine_image_recovery import enqueue_recovery
        enqueue_recovery(self.db, user_id=self.owner_user_id, asin=asin, title_hint=title_hint)
        self.db.commit()

    def _filter_cached_gallery(self, cache: ProductMediaCache) -> dict:
        urls = [str(value or "").strip() for value in (cache.gallery_image_urls_json or [])]
        if not urls and cache.primary_image_url:
            urls = [str(cache.primary_image_url).strip()]
        ids = list(cache.local_asset_ids_json or [])
        hash_inputs: list[str | None] = []
        for index, url in enumerate(urls):
            source_url = url
            asset = None
            if index < len(ids):
                try:
                    asset = self.db.get(Image, int(ids[index]))
                except (TypeError, ValueError):
                    asset = None
            if asset is None and str(url).startswith(("/media/", "/api/media/")):
                relative = str(url).split("/media/", 1)[1].lstrip("/")
                candidate_path = (self.storage.root / relative).resolve()
                try:
                    candidate_path.relative_to(self.storage.root.resolve())
                    asset = self.db.execute(select(Image).where(Image.local_path == str(candidate_path)).order_by(Image.id.desc()).limit(1)).scalar_one_or_none()
                except ValueError:
                    asset = None
            if asset:
                source_url = str(asset.source_url or url)
            digest = PRIME_LOGO_SHA256 if PRIME_LOGO_URL_PART in source_url.lower() else None
            if digest is None and str(url).startswith(("/media/", "/api/media/")):
                relative = str(url).split("/media/", 1)[1].lstrip("/")
                candidate_path = (self.storage.root / relative).resolve()
                try:
                    candidate_path.relative_to(self.storage.root.resolve())
                    file_quality = validate_image_file(str(candidate_path))
                    if file_quality.get("evidence", {}).get("sha256") == PRIME_LOGO_SHA256:
                        digest = PRIME_LOGO_SHA256
                except (ValueError, OSError):
                    pass
            hash_inputs.append(digest)
        kept, rejected = filter_known_placeholders(urls, hashes=hash_inputs)
        technically_usable: list[str] = []
        technical_rejected: list[dict] = []
        for index, url in enumerate(urls):
            if url not in kept:
                continue
            if url.startswith(("/media/", "/api/media/")):
                relative = url.split("/media/", 1)[1].lstrip("/")
                local_path = (self.storage.root / relative).resolve()
                try:
                    local_path.relative_to(self.storage.root.resolve())
                    quality = validate_image_file(str(local_path))
                except ValueError:
                    quality = {"verdict": "unreachable", "reasons": ["local_media_path_outside_storage_root"]}
                if quality.get("verdict") in {"unreachable", "decode_failed"}:
                    technical_rejected.append({"index": index, "url": url, "verdict": quality["verdict"], "reasons": quality.get("reasons")})
                    continue
            technically_usable.append(url)
        rejected.extend(technical_rejected)
        kept = technically_usable
        if rejected:
            keep_indexes = [i for i, url in enumerate(urls) if url in kept]
            cache.gallery_image_urls_json = kept
            cache.local_asset_ids_json = [ids[i] for i in keep_indexes if i < len(ids)]
            cache.primary_image_url = kept[0] if kept else None
            if not kept:
                cache.fetch_status = "blocked"
                cache.fetch_error = "confirmed_placeholder;no_usable_product_candidates"
            else:
                cache.fetch_error = "confirmed_placeholder_filtered;remaining_candidates_pending_identity_review"
                cache.fetch_status = "fetched"
            self.db.add(cache)
            self.db.commit()
            self.db.refresh(cache)
        result = self._cached_result(cache, status="cached" if cache.fetch_status == "fetched" else cache.fetch_status)
        result["rejected_images"] = rejected
        result["image_quality"] = {
            "verdict": "identity_unverified" if kept else ("confirmed_placeholder" if rejected else "unreachable"),
            "reasons": ["remaining_candidates_pending_operator_review"] if kept else (["known_placeholder_filtered"] if rejected else ["no_usable_candidates"]),
        }
        return result

    @staticmethod
    def _cached_result(cache: ProductMediaCache, *, status: str | None = None) -> dict:
        return {
            "status": status or cache.fetch_status or "blocked",
            "primary_image_url": cache.primary_image_url,
            "gallery_image_urls": cache.gallery_image_urls_json or [],
            "local_asset_ids": cache.local_asset_ids_json or [],
            "fetch_error": cache.fetch_error,
            "description": None,
        }

    @staticmethod
    def _automatic_retry_due(cache: ProductMediaCache) -> bool:
        error = str(cache.fetch_error or "").strip().lower()
        if cache.fetch_status == "manual_only" or error in _PERMANENT_MEDIA_ERRORS or error.startswith(("http_403", "http_404")):
            return False
        attempts = int(cache.fetch_attempt_count or 0)
        if attempts >= _MAX_AUTOMATIC_MEDIA_ATTEMPTS:
            return False
        now = datetime.utcnow()
        if cache.next_retry_at and cache.next_retry_at > now:
            return False
        # Legacy failures predate the retry columns. Avoid immediately repeating
        # a known transient response during the first five minutes after deploy.
        if attempts == 0 and cache.fetched_at and now < cache.fetched_at + timedelta(minutes=5):
            return False
        return True

    def fetch_primary_image(self, asin: str) -> str | None:
        return self.lookup_by_asin(asin).get("primary_image_url")

    def fetch_gallery_images(self, asin: str) -> list[str]:
        return self.lookup_by_asin(asin).get("gallery_image_urls") or []

    def cache_gallery_from_remote_urls(self, *, asin: str, image_urls: list[str], title_hint: str | None = None, source_provider: str = "bridge_browser") -> dict:
        cleaned, rejected = filter_known_placeholders([str(url).strip() for url in image_urls if str(url).strip() and _is_amazon_media_url(url)])
        existing = self.db.execute(select(ProductMediaCache).where(ProductMediaCache.asin == asin, ProductMediaCache.marketplace_region == settings.amazon_marketplace_region.upper())).scalar_one_or_none()
        prior_urls, prior_ids = [], []
        if existing:
            prior_result = self._filter_cached_gallery(existing)
            prior_urls = list(prior_result.get("gallery_image_urls") or [])
            rejected.extend(prior_result.get("rejected_images") or [])
            prior_ids = list(existing.local_asset_ids_json or [])[:len(prior_urls)]
            cleaned = [url for url in cleaned if url not in prior_urls]
        if not cleaned:
            if prior_urls and existing:
                result = self._filter_cached_gallery(existing)
                result["rejected_images"] = [*result.get("rejected_images", []), *rejected]
                return result
            result = self._cache_result(
                asin,
                product_url=self.get_product_url(asin),
                gallery_image_urls=[],
                local_asset_ids=[],
                primary_image_url=None,
                fetch_status="blocked",
                fetch_error="confirmed_placeholder_only" if rejected else "no_images_found",
                source_provider=source_provider,
            )
            self._queue_browser_recovery(asin, title_hint)
            return result
        basenames = _build_filename_variants(title_hint or asin, asin, limit=12)
        images: list[Image] = []
        public_urls: list[str] = []
        for index, url in enumerate(cleaned[:12]):
            basename = basenames[index] if index < len(basenames) else f"{(basenames[0] if basenames else 'vine-product')}-{index + 1}"
            try:
                image_bytes, quality = fetch_candidate_image(url)
                fmt = str(quality.get("evidence", {}).get("format") or "JPEG").lower()
                extension = ".png" if fmt == "png" else ".webp" if fmt == "webp" else ".jpg"
                local_path = self.storage.save_bytes(image_bytes, extension=extension, prefix="amazon-vine")
            except Exception:
                continue
            if self.owner_user_id is not None:
                image = Image(
                    user_id=self.owner_user_id,
                    source_url=url,
                    local_path=local_path,
                    image_metadata={
                        "source": "amazon_vine",
                        "asin": asin,
                        "title_hint": title_hint,
                        "sequence": len(images) + 1,
                        "provider": source_provider,
                        "identity_state": "unverified",
                        "rights_state": "unverified",
                        "quality_evidence": quality.get("evidence"),
                    },
                )
                self.db.add(image)
                self.db.flush()
                images.append(image)
            public_urls.append(_to_public_media_path(local_path))
        if not public_urls and not prior_urls:
            result = self._cache_result(
                asin,
                product_url=self.get_product_url(asin),
                gallery_image_urls=[],
                local_asset_ids=[],
                primary_image_url=None,
                fetch_status="blocked",
                fetch_error="no_images_saved",
                source_provider=source_provider,
            )
            self._queue_browser_recovery(asin, title_hint)
            return result
        public_urls, merge_rejected = merge_gallery_candidates(prior_urls, public_urls)
        rejected.extend(merge_rejected)
        prior_images = []
        for asset_id in prior_ids:
            asset = self.db.get(Image, int(asset_id))
            if asset:
                prior_images.append(asset)
        images = [*prior_images, *images]
        result = self._cache_result(
            asin,
            product_url=self.get_product_url(asin),
            gallery_image_urls=public_urls,
            local_asset_ids=[image.id for image in images],
            primary_image_url=public_urls[0] if public_urls else None,
            fetch_status="fetched",
            fetch_error=None,
            source_provider=source_provider,
        )
        result["rejected_images"] = rejected
        result["image_quality"] = {"verdict": "identity_unverified", "reasons": ["page_identity_evidence_pending_review"]}
        return result

    def _lookup_from_product_page(self, asin: str, *, title_hint: str | None = None) -> dict:
        product_url = self.get_product_url(asin)
        try:
            request_headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
                "Upgrade-Insecure-Requests": "1",
            }
            status_code, html = _fetch_amazon_html(product_url, request_headers)
            if status_code >= 400:
                return self._cache_result(
                    asin,
                    product_url=product_url,
                    gallery_image_urls=[],
                    local_asset_ids=[],
                    primary_image_url=None,
                    fetch_status="blocked",
                    fetch_error=f"http_{status_code}",
                    source_provider="page_metadata",
                )

            gallery = _extract_amazon_product_images(html)
            description = _extract_product_description(html)
            if not gallery:
                result = self._cache_result(
                    asin,
                    product_url=product_url,
                    gallery_image_urls=[],
                    local_asset_ids=[],
                    primary_image_url=None,
                    fetch_status="blocked",
                    fetch_error="product_image_metadata_not_found",
                    source_provider="page_metadata",
                )
                result["description"] = description
                self._queue_browser_recovery(asin, title_hint)
                return result

            gallery = gallery[:12]
            basenames = _build_filename_variants(title_hint or asin, asin, limit=12)
            images: list[Image] = []
            public_urls: list[str] = []
            for index, url in enumerate(gallery):
                basename = basenames[index] if index < len(basenames) else f"{(basenames[0] if basenames else 'vine-product')}-{index + 1}"
                try:
                    image_bytes, quality = fetch_candidate_image(url)
                    fmt = str(quality.get("evidence", {}).get("format") or "JPEG").lower()
                    extension = ".png" if fmt == "png" else ".webp" if fmt == "webp" else ".jpg"
                    local_path = self.storage.save_bytes(image_bytes, extension=extension, prefix="amazon-vine")
                except Exception:
                    continue
                if self.owner_user_id is not None:
                    image = Image(
                        user_id=self.owner_user_id,
                        source_url=url,
                        local_path=local_path,
                        image_metadata={
                            "source": "amazon_vine",
                            "asin": asin,
                            "title_hint": title_hint,
                            "sequence": len(images) + 1,
                            "identity_state": "unverified",
                            "rights_state": "unverified",
                            "quality_evidence": quality.get("evidence"),
                        },
                    )
                    self.db.add(image)
                    self.db.flush()
                    images.append(image)
                public_urls.append(_to_public_media_path(local_path))
            if not public_urls:
                result = self._cache_result(
                    asin,
                    product_url=product_url,
                    gallery_image_urls=[],
                    local_asset_ids=[],
                    primary_image_url=None,
                    fetch_status="blocked",
                    fetch_error="no_images_saved",
                    source_provider="page_metadata",
                )
                result["description"] = description
                self._queue_browser_recovery(asin, title_hint)
                return result

            result = self._cache_result(
                asin,
                product_url=product_url,
                gallery_image_urls=public_urls,
                local_asset_ids=[image.id for image in images],
                primary_image_url=public_urls[0] if public_urls else None,
                fetch_status="fetched",
                fetch_error=None,
                source_provider="page_metadata",
            )
            result["description"] = description
            # Downloadability does not prove the page/image identity or
            # rights. Queue the exact-ASIN browser gallery for evidence while
            # retaining these candidates as unverified draft references.
            self._queue_browser_recovery(asin, title_hint)
            return result
        except Exception as exc:  # noqa: BLE001
            result = self._cache_result(
                asin,
                product_url=product_url,
                gallery_image_urls=[],
                local_asset_ids=[],
                primary_image_url=None,
                fetch_status="blocked",
                fetch_error=str(exc),
                source_provider="page_metadata",
            )
            result["description"] = None
            return result

    def fetch_product_page_description(self, asin: str, *, title_hint: str | None = None) -> str | None:
        return self.fetch_product_page_facts(asin, title_hint=title_hint).get("description")

    def fetch_product_page_facts(self, asin: str, *, title_hint: str | None = None) -> dict:
        """Return source facts used to enrich a Vine draft.

        This intentionally does not persist unverified text as a listing. The
        Vine service records the facts as Amazon provenance and creates its own
        concise description from them.
        """
        product_url = self.get_product_url(asin)
        try:
            request_headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
                "Upgrade-Insecure-Requests": "1",
            }
            status_code, html = _fetch_amazon_html(product_url, request_headers)
            if status_code >= 400:
                return {}
            return _extract_amazon_product_facts(html)
        except Exception:
            return {}

    def _cache_result(
        self,
        asin: str,
        *,
        product_url: str,
        gallery_image_urls: list[str],
        local_asset_ids: list[int],
        primary_image_url: str | None,
        fetch_status: str,
        fetch_error: str | None,
        source_provider: str,
    ) -> dict:
        cache = self.db.execute(
            select(ProductMediaCache).where(
                ProductMediaCache.asin == asin,
                ProductMediaCache.marketplace_region == settings.amazon_marketplace_region.upper(),
            )
        ).scalar_one_or_none()
        if cache is None:
            cache = ProductMediaCache(asin=asin, marketplace_region=settings.amazon_marketplace_region.upper())
        cache.product_url = product_url
        cache.primary_image_url = primary_image_url
        cache.gallery_image_urls_json = gallery_image_urls
        cache.local_asset_ids_json = local_asset_ids
        cache.source_provider = source_provider
        cache.fetch_status = fetch_status
        cache.fetch_error = fetch_error
        now = datetime.utcnow()
        cache.fetched_at = now
        if fetch_status == "fetched":
            cache.fetch_attempt_count = 0
            cache.next_retry_at = None
        elif source_provider == "page_metadata" and fetch_error:
            attempts = int(cache.fetch_attempt_count or 0) + 1
            cache.fetch_attempt_count = attempts
            normalized_error = str(fetch_error).strip().lower()
            transient = (
                normalized_error.startswith(("http_429", "http_5", "http_408"))
                or "timeout" in normalized_error
                or "temporar" in normalized_error
                or "connect" in normalized_error
            )
            if transient and attempts < _MAX_AUTOMATIC_MEDIA_ATTEMPTS:
                delay_minutes = min(5 * (3 ** (attempts - 1)), 720)
                cache.next_retry_at = now + timedelta(minutes=delay_minutes)
            else:
                cache.next_retry_at = None
        self.db.add(cache)
        self.db.commit()
        self.db.refresh(cache)
        return {
            "status": cache.fetch_status,
            "primary_image_url": cache.primary_image_url,
            "gallery_image_urls": cache.gallery_image_urls_json or [],
            "local_asset_ids": cache.local_asset_ids_json or [],
            "fetch_error": cache.fetch_error,
        }


def _to_public_media_path(path: str) -> str:
    marker = "/storage/"
    if marker in path:
        return f"/media/{path.split(marker, 1)[1]}"
    return path


def _amazon_domain_suffix(region: str | None) -> str:
    normalized = (region or "US").strip().upper()
    return {
        "US": "com",
        "CA": "ca",
        "MX": "com.mx",
        "BR": "com.br",
        "UK": "co.uk",
        "GB": "co.uk",
        "DE": "de",
        "FR": "fr",
        "IT": "it",
        "ES": "es",
        "NL": "nl",
        "SE": "se",
        "PL": "pl",
        "TR": "com.tr",
        "AE": "ae",
        "SA": "sa",
        "EG": "eg",
        "IN": "in",
        "JP": "co.jp",
        "AU": "com.au",
        "SG": "sg",
    }.get(normalized, "com")


def _build_filename_variants(label: str, asin: str, limit: int = 8) -> list[str]:
    raw = re.sub(r"[^a-z0-9]+", " ", str(label or "").lower()).strip()
    tokens = [token for token in raw.split() if len(token) > 2]
    if not tokens:
        tokens = ["vine", "product"]
    unique_tokens: list[str] = []
    seen = set()
    for token in tokens:
        if token in seen:
            continue
        seen.add(token)
        unique_tokens.append(token)
    product_slug = "-".join(unique_tokens[:10])[:72].strip("-") or "amazon-vine-product"
    # The source gallery does not reliably label each angle.  Use honest,
    # varied image purposes rather than unsupported marketing terms or random
    # identifiers. A numeric suffix is added by storage only if necessary.
    purposes = [
        "product-front",
        "product-angle",
        "product-detail",
        "product-features",
        "product-packaging",
        "product-specification",
        "product-gallery",
        "product-in-use",
        "included-components",
        "product-dimensions",
        "product-rear-view",
        "product-additional-view",
    ]
    return [f"{product_slug}-{purpose}"[:90].strip("-") for purpose in purposes[:limit]]
