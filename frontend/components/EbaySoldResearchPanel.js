import { useEffect, useState } from "react";

import Button from "./ui/button";
import {
  applyPricingRecommendation,
  capturePricingResearchClipboard,
  createPricingResearchSession,
  decidePricingResearchSession,
  fetchLatestPricingResearchForListing,
  fetchPricingResearchSession,
} from "../lib/api";

function dollars(value) {
  return Number.isFinite(Number(value)) ? `$${Number(value).toFixed(2)}` : "—";
}

export default function EbaySoldResearchPanel({ listing, onListingUpdated }) {
  const [session, setSession] = useState(null);
  const [analysis, setAnalysis] = useState(null);
  const [selectedUrl, setSelectedUrl] = useState("");
  const [clipboard, setClipboard] = useState({ html_fragment: "", plain_text: "" });
  const [attestsSold, setAttestsSold] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [showComparables, setShowComparables] = useState(false);
  const [showExclusions, setShowExclusions] = useState(false);

  const refreshSession = async (sessionId) => {
    const saved = await fetchPricingResearchSession(sessionId);
    setSession(saved);
    setAnalysis(saved.analysis?.recommendation || saved.analysis || null);
    return saved;
  };

  useEffect(() => {
    let cancelled = false;
    if (!listing?.id) return undefined;
    fetchLatestPricingResearchForListing(listing.id).then((result) => {
      if (cancelled || !result?.session) return;
      const saved = result.session;
      setSession(saved);
      setAnalysis(saved.analysis?.recommendation || saved.analysis || null);
      setSelectedUrl(saved.search_url || "");
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [listing?.id]);

  const openResearch = async () => {
    setBusy(true);
    setMessage("");
    try {
      const created = await createPricingResearchSession(listing.id);
      setSession(created);
      setAnalysis(null);
      setSelectedUrl(created.search_url);
      setClipboard({ html_fragment: "", plain_text: "" });
      let extensionResult = null;
      const onExtensionMessage = (event) => {
        const data = event.data || {};
        if (event.source === window && event.origin === window.location.origin
          && data.source === "posterpro-extension" && data.type === "EBAY_RESEARCH_TAB_OPENED") {
          extensionResult = data;
        }
      };
      window.addEventListener("message", onExtensionMessage);
      window.postMessage({ source: "posterpro-settings", type: "OPEN_EBAY_SOLD_RESEARCH", search_url: created.search_url }, window.location.origin);
      await new Promise((resolve) => window.setTimeout(resolve, 700));
      window.removeEventListener("message", onExtensionMessage);
      setMessage(extensionResult?.ok
        ? "Opened in a background tab. Sign in normally if prompted, then copy visible result cards and paste below."
        : "The paired browser did not confirm opening the search. Use a query link below; PosterPro does not read the eBay page.");
    } catch (error) {
      setMessage(error?.message || "Could not create the eBay research session.");
    } finally { setBusy(false); }
  };

  const captureResults = async () => {
    if (!session?.session_id) return;
    setBusy(true);
    setMessage("");
    try {
      const result = await capturePricingResearchClipboard(session.session_id, {
        capture_page_url: selectedUrl || session.search_url,
        html_fragment: clipboard.html_fragment,
        plain_text: clipboard.plain_text,
        operator_attests_sold: attestsSold,
      });
      await refreshSession(session.session_id);
      setAnalysis(result.recommendation || null);
      setClipboard({ html_fragment: "", plain_text: "" });
      setMessage(`${result.captured} comparable(s) saved · ${result.verified_sold || 0} independently verified · ${result.operator_attested_sold} operator-attested sold · ${result.duplicates} duplicate(s). Current price unchanged.`);
    } catch (error) {
      setMessage(error?.message || "No result cards were structured. Copy visible cards from the Sold Items page and paste again.");
    } finally { setBusy(false); }
  };

  const keepCurrent = async () => {
    if (!session?.session_id) return;
    setBusy(true);
    try {
      await decidePricingResearchSession(session.session_id, "KEEP_CURRENT_PRICE");
      await refreshSession(session.session_id);
      setMessage(`Current price ${dollars(listing.listing_price ?? listing.suggested_price)} retained. Decision saved.`);
    } catch (error) { setMessage(error?.message || "Could not save the current-price decision."); }
    finally { setBusy(false); }
  };

  const approvePrice = async (strategy) => {
    if (!session?.session_id) return;
    setBusy(true);
    try {
      await applyPricingRecommendation(listing.id, { strategy, research_session_id: session.session_id });
      const refreshed = await onListingUpdated();
      setMessage(`Approved ${dollars(refreshed?.listing_price)} for this listing. The choice is recorded in research history.`);
      await refreshSession(session.session_id);
    } catch (error) { setMessage(error?.message || "This recommendation cannot be applied with the available evidence."); }
    finally { setBusy(false); }
  };

  const recommendationReady = analysis?.recommendation_eligible === true;
  const comparables = session?.comparables || [];
  const included = analysis?.included_comps || [];
  const excluded = analysis?.excluded_comps || [];

  return (
    <section className="mt-5 rounded-xl border border-slate-200 bg-slate-50 p-4" aria-label="eBay Sold Items research">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="font-semibold text-slate-900">eBay Sold Items research</h3>
          <p className="mt-1 text-sm text-slate-600">Ordinary Sold Items search; Seller Hub is not required. PosterPro structures only the result cards you copy.</p>
        </div>
        <Button type="button" variant="outline" disabled={busy || !listing?.id} onClick={openResearch}>
          {busy ? "Preparing…" : session ? "REFRESH RESEARCH" : "RESEARCH EBAY SOLD PRICES"}
        </Button>
      </div>

      {session?.search_url ? <div className="mt-3 space-y-2 text-sm">
        <p className="text-xs text-slate-600">Choose an exact-first query generated from this item:</p>
        {(session.search_queries?.length ? session.search_queries : [{ label: "Sold search", query: session.search_query, search_url: session.search_url }]).map((query, index) => (
          <label key={`${query.query}-${index}`} className="flex flex-wrap items-center gap-2">
            <input type="radio" checked={(selectedUrl || session.search_url) === query.search_url} onChange={() => setSelectedUrl(query.search_url)} />
            <a className="text-blue-700 underline" href={query.search_url} target="_blank" rel="noreferrer">{query.label}: {query.query}</a>
          </label>
        ))}
        <label className="block pt-2 text-xs font-medium text-slate-700" htmlFor="ebay-sold-clipboard">Select visible result cards in the eBay tab, copy, then paste here. Do not type JSON.</label>
        <textarea id="ebay-sold-clipboard" className="min-h-24 w-full rounded-lg border border-slate-300 bg-white p-2 text-xs" value={clipboard.plain_text}
          onPaste={(event) => { event.preventDefault(); setClipboard({ html_fragment: event.clipboardData?.getData("text/html") || "", plain_text: event.clipboardData?.getData("text/plain") || "" }); }}
          onChange={(event) => setClipboard((previous) => ({ ...previous, plain_text: event.target.value }))}
          placeholder="Paste copied visible result cards here." />
        <label className="flex items-start gap-2 text-xs text-slate-700"><input type="checkbox" checked={attestsSold} onChange={(event) => setAttestsSold(event.target.checked)} />I reviewed these copied results on eBay and attest the dated results are sold observations. This does not make them independently verified.</label>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" size="sm" disabled={busy || (!clipboard.html_fragment && !clipboard.plain_text)} onClick={captureResults}>{busy ? "CAPTURING…" : "CAPTURE RESULTS"}</Button>
          <Button type="button" size="sm" variant="outline" disabled={busy} onClick={keepCurrent}>KEEP CURRENT PRICE</Button>
        </div>
      </div> : null}

      {analysis ? <div className="mt-4 rounded-lg border border-slate-200 bg-white p-3">
        <p className="text-sm font-semibold text-slate-900">Pricing recommendation · {analysis.pricing_provenance || "evidence review"}</p>
        <p className="mt-1 text-xs text-slate-600">Confidence {Math.round(Number(analysis.confidence || 0) * 100)}% · {analysis.verified_sold_comp_count || 0} independently verified sold · {analysis.operator_attested_sold_comp_count || 0} operator-attested sold. Asking prices and unverified observations are not sold evidence.</p>
        {analysis.warning ? <p className="mt-1 text-xs text-amber-800">{analysis.warning}</p> : null}
        <div className="mt-3 flex flex-wrap gap-2">
          {[["QUICK SALE", "quick_sale", analysis.quick_sale_price], ["MARKET PRICE", "recommended", analysis.recommended_price], ["MAXIMUM RETURN", "stretch", analysis.stretch_price]].map(([label, strategy, price]) => (
            <Button key={strategy} type="button" size="sm" variant="outline" disabled={busy || !recommendationReady || !(Number(price) > 0)} onClick={() => approvePrice(strategy)}>
              APPROVE {label} {dollars(price)}
            </Button>
          ))}
        </div>
        <div className="mt-2 flex flex-wrap gap-2 text-xs">
          <button type="button" className="underline" onClick={() => setShowComparables((value) => !value)}>VIEW COMPARABLES ({included.length || comparables.filter((item) => item.match_confidence > 0).length})</button>
          <button type="button" className="underline" onClick={() => setShowExclusions((value) => !value)}>REVIEW EXCLUSIONS ({excluded.length || comparables.filter((item) => item.match_confidence <= 0).length})</button>
        </div>
        {showComparables ? <div className="mt-2 space-y-1">{(included.length ? included : comparables.filter((item) => item.match_confidence > 0)).map((item, index) => <p key={`${item.source_record_id || item.source_url || item.id}-${index}`} className="text-xs"><a className="underline" href={item.source_url} target="_blank" rel="noreferrer">{item.title}</a> · {dollars(item.total_price ?? item.price)} · shipping {item.shipping_price == null ? "unknown" : dollars(item.shipping_price)} · {item.condition || "condition unknown"} · {item.verification_status || item.comp_type}</p>)}</div> : null}
        {showExclusions ? <div className="mt-2 space-y-1">{(excluded.length ? excluded : comparables.filter((item) => item.match_confidence <= 0)).map((item, index) => <p key={`${item.source_record_id || item.source_url || item.id}-${index}`} className="text-xs text-amber-800">{item.title} · {item.reason_excluded || item.match_reason || "not accepted as a product match"} · {item.verification_status}</p>)}</div> : null}
        <p className="mt-2 text-xs text-slate-600">Current listing price: {dollars(listing.listing_price ?? listing.suggested_price)}. Recommendations do not change it until you approve one.</p>
      </div> : null}
      {message ? <p className="mt-3 text-xs text-slate-700" role="status">{message}</p> : null}
    </section>
  );
}
