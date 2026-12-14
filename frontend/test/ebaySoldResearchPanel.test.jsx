import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import EbaySoldResearchPanel from "../components/EbaySoldResearchPanel";
import {
  applyPricingRecommendation,
  capturePricingResearchClipboard,
  createPricingResearchSession,
  decidePricingResearchSession,
  fetchLatestPricingResearchForListing,
  fetchPricingResearchSession,
} from "../lib/api";

vi.mock("../lib/api", () => ({
  applyPricingRecommendation: vi.fn(),
  capturePricingResearchClipboard: vi.fn(),
  createPricingResearchSession: vi.fn(),
  decidePricingResearchSession: vi.fn(),
  fetchLatestPricingResearchForListing: vi.fn(),
  fetchPricingResearchSession: vi.fn(),
}));

const searchUrl = "https://www.ebay.com/sch/i.html?_nkw=Keurig+K50&LH_Sold=1&LH_Complete=1";
const listing = { id: 91, title: "Keurig K-Classic K50", listing_price: 59.99, suggested_price: 55 };
const recommendation = {
  recommendation_eligible: true,
  pricing_provenance: "operator_attested_sold_comps",
  confidence: 0.51,
  verified_sold_comp_count: 0,
  operator_attested_sold_comp_count: 2,
  quick_sale_price: 39,
  recommended_price: 41,
  stretch_price: 44,
  included_comps: [],
  excluded_comps: [],
};

describe("eBay Sold research on the active Listing Editor", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    fetchLatestPricingResearchForListing.mockResolvedValue({ session: null });
    createPricingResearchSession.mockResolvedValue({
      session_id: 7,
      search_query: "Keurig K50",
      search_url: searchUrl,
      search_queries: [{ label: "Brand + model", query: "Keurig K50", search_url: searchUrl }],
    });
    fetchPricingResearchSession.mockResolvedValue({ session_id: 7, search_url: searchUrl, comparables: [] });
    capturePricingResearchClipboard.mockResolvedValue({
      captured: 2, duplicates: 0, operator_attested_sold: 2, verified_sold: 0,
      recommendation,
    });
    decidePricingResearchSession.mockResolvedValue({ decision: "KEEP_CURRENT_PRICE", current_price_preserved: true });
    applyPricingRecommendation.mockResolvedValue({ applied_price: 39 });
  });

  it("creates the ordinary Sold Items search, captures a selection, and retains the price until approval", async () => {
    render(<EbaySoldResearchPanel listing={listing} onListingUpdated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "RESEARCH EBAY SOLD PRICES" }));

    const queryLink = await screen.findByRole("link", { name: "Brand + model: Keurig K50" });
    expect(queryLink).toHaveAttribute("href", searchUrl);
    expect(createPricingResearchSession).toHaveBeenCalledWith(91);
    expect(queryLink).toHaveAttribute("target", "_blank");
    await waitFor(() => expect(screen.getByRole("button", { name: "REFRESH RESEARCH" })).toBeEnabled());

    fireEvent.change(screen.getByLabelText(/Select visible result cards/), { target: { value: "copied visible result cards" } });
    fireEvent.click(screen.getByRole("button", { name: "CAPTURE RESULTS" }));
    await waitFor(() => expect(capturePricingResearchClipboard).toHaveBeenCalledWith(7, expect.objectContaining({
      capture_page_url: searchUrl,
      plain_text: "copied visible result cards",
      operator_attests_sold: false,
    })));
    expect(await screen.findByText(/Current listing price: \$59\.99/)).toBeVisible();
    expect(applyPricingRecommendation).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "KEEP CURRENT PRICE" }));
    await waitFor(() => expect(decidePricingResearchSession).toHaveBeenCalledWith(7, "KEEP_CURRENT_PRICE"));
    expect(await screen.findByText(/Current price \$59\.99 retained/)).toBeVisible();
  });

  it("uses the existing approval endpoint only after an explicit strategy click", async () => {
    const onListingUpdated = vi.fn().mockResolvedValue({ ...listing, listing_price: 39 });
    fetchLatestPricingResearchForListing.mockResolvedValue({ session: {
      session_id: 7,
      search_url: searchUrl,
      search_query: "Keurig K50",
      search_queries: [{ label: "Brand + model", query: "Keurig K50", search_url: searchUrl }],
      analysis: { recommendation },
      comparables: [],
    } });
    render(<EbaySoldResearchPanel listing={listing} onListingUpdated={onListingUpdated} />);

    fireEvent.click(await screen.findByRole("button", { name: "APPROVE QUICK SALE $39.00" }));
    await waitFor(() => expect(applyPricingRecommendation).toHaveBeenCalledWith(91, {
      strategy: "quick_sale", research_session_id: 7,
    }));
    expect(onListingUpdated).toHaveBeenCalled();
  });
});
