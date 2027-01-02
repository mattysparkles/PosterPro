"""Parse only content deliberately copied by an operator from a visible page.

This module never contacts eBay and is not a DOM/browser scraper. The caller
supplies a bounded clipboard fragment after selecting and copying visible
results. It records operator attestation separately from verified evidence.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


MAX_CAPTURE_CHARS = 250_000
MAX_CAPTURE_RESULTS = 100
PRICE_RE = re.compile(r"(?:US\s*)?\$\s*([\d,]+(?:\.\d{1,2})?)(?![\d.,])", re.I)
USD_AMOUNT_RE = re.compile(r"^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$")
SOLD_DATE_RE = re.compile(r"\bSold\s+((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})", re.I)
ITEM_ID_RE = re.compile(r"/itm/(?:[^/?#]+/)?(\d{9,15})(?:[/?#]|$)", re.I)
BEST_OFFER_RE = re.compile(r"best\s+offer\s+accepted", re.I)
UNSOLD_RE = re.compile(r"completed\s+unsold|ended\s+without\s+sale", re.I)


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    parent: "_Node | None" = None
    children: list["_Node | str"] = field(default_factory=list)

    def text(self) -> str:
        return " ".join((child if isinstance(child, str) else child.text()) for child in self.children)

    def anchors(self) -> list["_Node"]:
        found = [self] if self.tag == "a" else []
        for child in self.children:
            if isinstance(child, _Node):
                found.extend(child.anchors())
        return found

    def descendants(self) -> list["_Node"]:
        found = [self]
        for child in self.children:
            if isinstance(child, _Node):
                found.extend(child.descendants())
        return found


class _ClipboardTree(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag.lower(), {key.lower(): value or "" for key, value in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag.lower() not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag.lower():
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.stack[-1].children.append(re.sub(r"\s+", " ", data).strip())


def _date_text(value: str) -> str | None:
    match = SOLD_DATE_RE.search(value)
    return match.group(1).strip() if match else None


def _usd_amount(raw: str) -> float | None:
    if not USD_AMOUNT_RE.fullmatch(raw):
        return None
    try:
        value = round(float(raw.replace(",", "")), 2)
    except ValueError:
        return None
    return value if value > 0 else None


def parse_operator_clipboard(html_fragment: str, plain_text: str, capture_page_url: str) -> dict:
    html_fragment = str(html_fragment or "")[:MAX_CAPTURE_CHARS]
    plain_text = str(plain_text or "")[:MAX_CAPTURE_CHARS]
    page = urlsplit(str(capture_page_url or ""))
    if page.scheme != "https" or page.hostname != "www.ebay.com" or not page.path.startswith("/sch/"):
        raise ValueError("Open the ordinary eBay Sold Items search before capturing copied results.")
    params = dict(pair.split("=", 1) if "=" in pair else (pair, "") for pair in page.query.split("&") if pair)
    if params.get("LH_Sold") != "1" or params.get("LH_Complete") != "1":
        raise ValueError("The capture page must be an eBay Sold Items search with Sold and Completed filters enabled.")
    tree = _ClipboardTree()
    if html_fragment:
        tree.feed(html_fragment)
    rows, seen = [], set()
    for anchor in tree.root.anchors():
        raw_url = anchor.attrs.get("href", "")
        item_url = urljoin("https://www.ebay.com", raw_url)
        parsed = urlsplit(item_url)
        id_match = ITEM_ID_RE.search(parsed.path)
        if parsed.scheme != "https" or parsed.hostname not in {"www.ebay.com", "ebay.com"} or not id_match:
            continue
        item_id = id_match.group(1)
        if item_id in seen:
            continue
        title_node = next((item for item in anchor.descendants()
            if {"s-item__title", "s-card__title"} & set(item.attrs.get("class", "").split())), None)
        title = re.sub(r"\s+", " ", (title_node or anchor).text()).strip()
        node = anchor
        candidate_text = ""
        for _ in range(8):
            if node is None:
                break
            text = re.sub(r"\s+", " ", node.text()).strip()
            card_class = node.attrs.get("class", "").lower()
            if PRICE_RE.search(text) and (any(kind in card_class for kind in ("s-item", "s-card")) or _date_text(text) or node is not anchor):
                candidate_text = text
                if any(kind in card_class for kind in ("s-item", "s-card")) or len(text) >= len(title) + 12:
                    break
            node = node.parent
        if not candidate_text or not title:
            continue
        price_match = PRICE_RE.search(candidate_text)
        if not price_match:
            continue
        price = _usd_amount(price_match.group(1))
        if price is None:
            continue
        # Best Offer display prices may be asking prices, not accepted amounts.
        status = "COMPLETED_UNSOLD" if UNSOLD_RE.search(candidate_text) else "UNVERIFIED"
        ship_match = re.search(r"(?:\+\s*)?\$\s*([\d,]+(?:\.\d{1,2})?)(?![\d.,])\s+shipping", candidate_text, re.I)
        shipping = _usd_amount(ship_match.group(1)) if ship_match else (0.0 if re.search(r"free\s+shipping", candidate_text, re.I) else None)
        sold_match = SOLD_DATE_RE.search(candidate_text)
        condition_text = candidate_text[sold_match.end():] if sold_match else candidate_text[len(title):]
        condition_match = re.search(r"\b(For parts or not working|For parts|Open box|Pre[- ]Owned|New|Used)\b", condition_text, re.I)
        rows.append({
            "source_record_id": item_id, "title": title[:500], "price": price,
            "shipping_price": shipping, "currency": "USD", "condition": condition_match.group(1) if condition_match else None,
            "sold_date_text": _date_text(candidate_text), "source_url": item_url,
            "page_status_evidence": status, "display_text_hash": hashlib.sha256(candidate_text.encode()).hexdigest(), "display_text": candidate_text[:3000],
            "attestation_block_reason": "Best Offer accepted price is not independently established." if BEST_OFFER_RE.search(candidate_text) else None,
        })
        seen.add(item_id)
        if len(rows) >= MAX_CAPTURE_RESULTS:
            break
    return {
        "comparables": rows,
        "parsed_count": len(rows),
        "capture_method": "operator_clipboard_selection",
        "capture_hash": hashlib.sha256((html_fragment + "\0" + plain_text).encode()).hexdigest(),
        "truncated": len(html_fragment) >= MAX_CAPTURE_CHARS or len(plain_text) >= MAX_CAPTURE_CHARS,
    }
