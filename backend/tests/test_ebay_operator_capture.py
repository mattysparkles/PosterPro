import pytest

from app.services.ebay_operator_capture import parse_operator_clipboard


SEARCH = "https://www.ebay.com/sch/i.html?_nkw=keurig+K-Classic&LH_Sold=1&LH_Complete=1"


def test_operator_clipboard_parses_visible_cards_and_deduplicates_item_urls():
    html = """
    <li class="s-item"><a class="s-item__link" href="https://www.ebay.com/itm/123456789012">
      <span class="s-item__title">Keurig K-Classic Coffee Maker Used</span>
      <span class="s-item__price">$39.99</span><span>+$8.50 shipping</span>
      <span>Sold Apr 12, 2026</span><span>Pre-Owned</span></a></li>
    <li class="s-item"><a href="https://www.ebay.com/itm/123456789012"><span>duplicate</span></a></li>
    """
    result = parse_operator_clipboard(html, "copied text", SEARCH)
    assert result["parsed_count"] == 1
    row = result["comparables"][0]
    assert row["source_record_id"] == "123456789012"
    assert row["title"] == "Keurig K-Classic Coffee Maker Used"
    assert row["price"] == 39.99
    assert row["shipping_price"] == 8.5
    assert row["sold_date_text"] == "Apr 12, 2026"
    assert row["condition"] == "Pre-Owned"
    assert row["page_status_evidence"] == "UNVERIFIED"
    assert row["source_url"].startswith("https://www.ebay.com/itm/")


def test_best_offer_display_price_cannot_be_operator_attested():
    html = """<li class="s-item"><a href="/itm/123456789013">
      <span>Keurig K-Classic</span><span>$25.00</span><span>Sold Apr 12, 2026</span>
      <span>Best Offer accepted</span></a></li>"""
    row = parse_operator_clipboard(html, "", SEARCH)["comparables"][0]
    assert row["attestation_block_reason"]


@pytest.mark.parametrize("displayed_price", ["$0.00", "$1,23", "$1.234,56", "€32,00", "£32.00"])
def test_invalid_or_unrecognized_currency_amounts_are_not_parsed_as_usd(displayed_price):
    html = f'''<li class="s-item"><a href="/itm/123456789014">
      <span class="s-item__title">Keurig K-Classic K50 Used</span>
      <span>{displayed_price}</span><span>Sold Apr 12, 2026</span></a></li>'''
    result = parse_operator_clipboard(html, "", SEARCH)
    assert result["parsed_count"] == 0
    assert result["comparables"] == []


def test_missing_shipping_remains_unknown_and_missing_sold_date_is_not_attestable():
    html = '''<li class="s-item"><a href="/itm/123456789015">
      <span class="s-item__title">Keurig K-Classic K50 Used</span>
      <span>$32.00</span><span>Pre-Owned</span></a></li>'''
    row = parse_operator_clipboard(html, "", SEARCH)["comparables"][0]
    assert row["shipping_price"] is None
    assert row["sold_date_text"] is None
    assert row["page_status_evidence"] == "UNVERIFIED"


@pytest.mark.parametrize("url", [
    "https://www.ebay.com/sch/i.html?_nkw=x&LH_Sold=1",
    "https://www.ebay.com/sch/i.html?_nkw=x&LH_Complete=1",
    "https://example.com/sch/i.html?_nkw=x&LH_Sold=1&LH_Complete=1",
])
def test_rejects_non_sold_search_capture_url(url):
    with pytest.raises(ValueError):
        parse_operator_clipboard("", "", url)
