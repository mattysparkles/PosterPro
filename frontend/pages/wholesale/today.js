import Head from 'next/head';
import { useEffect, useMemo, useState } from 'react';
import { toThumbnailImageUrl } from '../../lib/api';

const API = '/api/public/stores/carriescloset/wholesale/today';
const money = (value) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(Number(value || 0));

export default function WholesaleToday({ initialData }) {
  const [data, setData] = useState(initialData);
  const [selected, setSelected] = useState(() => Object.fromEntries((initialData?.products || []).map((item) => [item.asin, true])));
  const [offers, setOffers] = useState({});
  const [lotOffer, setLotOffer] = useState('');
  const [zoomed, setZoomed] = useState(null);
  const [photoIndexes, setPhotoIndexes] = useState({});
  const [photoFallbacks, setPhotoFallbacks] = useState({});
  const [brokenPhotos, setBrokenPhotos] = useState({});

  useEffect(() => {
    if (initialData) return;
    fetch(API).then((response) => { if (!response.ok) throw new Error('Catalog unavailable'); return response.json(); }).then((body) => {
      setData(body);
      setSelected(Object.fromEntries((body.products || []).map((item) => [item.asin, true])));
    }).catch(() => setData({ products: [], missing: [], requested_count: 30, unavailable: true }));
  }, [initialData]);

  const totals = useMemo(() => {
    const items = (data?.products || []).filter((item) => selected[item.asin]);
    const reference = items.reduce((sum, item) => sum + Number(item.verified_retail_price ?? item.etv_reference_only ?? 0), 0);
    const cash = lotOffer.trim() === '' ? items.reduce((sum, item) => sum + Number(offers[item.asin] || 0), 0) : Number(lotOffer || 0);
    return { count: items.length, reference, cash };
  }, [data, selected, offers, lotOffer]);

  const reset = () => {
    setSelected(Object.fromEntries((data?.products || []).map((item) => [item.asin, true])));
    setOffers({});
    setLotOffer('');
  };

  return <>
    <Head>
      <title>PosterPro — Wholesale Inventory Clearance</title>
      <meta name="description" content="Brand new, unopened PosterPro wholesale inventory available today." />
      <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
    </Head>
    <main className="wholesale-page">
      <header className="wholesale-header">
        <p className="wholesale-brand">POSTERPRO</p>
        <h1>{data?.title || 'PosterPro — Wholesale Inventory Clearance'}</h1>
        <p className="wholesale-subtitle">{data?.subtitle || 'Brand New • Unopened • Available Today'}</p>
      </header>

      <section className="wholesale-calculator" aria-label="Offer calculator">
        <div className="wholesale-total"><span>Selected items</span><strong>{totals.count}</strong></div>
        <div className="wholesale-total"><span>Combined reference value</span><strong>{money(totals.reference)}</strong></div>
        <label className="wholesale-total wholesale-total-cash"><span>Total buyer cash offer</span><strong>{money(totals.cash)}</strong></label>
        <label className="wholesale-lot">Whole-lot offer<input aria-label="Whole-lot offer" inputMode="decimal" type="number" min="0" step="0.01" value={lotOffer} onChange={(event) => setLotOffer(event.target.value)} placeholder="Optional total offer" /></label>
        <button type="button" className="wholesale-button wholesale-reset" onClick={reset}>Reset offers</button>
        <p className="wholesale-reference-note">Reference values are labeled by source. ETV is shown separately and is not a retail price. Offers stay on this device and are not submitted.</p>
      </section>

      <div className="wholesale-actions"><span>{data?.products?.length || 0} exact-ASIN matches</span><button type="button" className="wholesale-button" onClick={() => window.print()}>Print catalog</button></div>
      {data?.missing?.length ? <p className="wholesale-match-note">{data.missing.length} of the 30 requested ASINs have no matching in-stock PosterPro listing and are omitted from the offer catalog.</p> : null}
      {data?.unavailable ? <p role="alert" className="wholesale-match-note">The catalog could not be loaded. Refresh this page to retry.</p> : null}

      <section className="wholesale-list" aria-label="Wholesale products">
        {(data?.products || []).map((item) => {
          const images = item.image_urls || [];
          const photoIndex = Math.min(photoIndexes[item.asin] || 0, Math.max(0, images.length - 1));
          const image = images[photoIndex];
          const photoKey = `${item.asin}:${photoIndex}`;
          const source = image && (photoFallbacks[photoKey] ? image : toThumbnailImageUrl(image, 512, 512));
          return <article className={`wholesale-card ${selected[item.asin] ? '' : 'wholesale-card-unselected'}`} key={item.asin}>
            <label className="wholesale-select"><input type="checkbox" checked={Boolean(selected[item.asin])} onChange={(event) => setSelected((current) => ({ ...current, [item.asin]: event.target.checked }))} /><span>Select item</span></label>
            <div className="wholesale-photo-wrap">
              {image && !brokenPhotos[photoKey] ? <button type="button" className="wholesale-photo-button" onClick={() => setZoomed(image)} aria-label={`Enlarge photo of ${item.title}`}><img className="wholesale-photo" src={source} alt={`${item.title} product photo ${photoIndex + 1} of ${images.length}`} onError={() => {
                if (!photoFallbacks[photoKey] && image.startsWith('/media/')) setPhotoFallbacks((current) => ({ ...current, [photoKey]: true }));
                else setBrokenPhotos((current) => ({ ...current, [photoKey]: true }));
              }} /></button> : <div className="wholesale-photo-missing">{image ? 'This product photo could not be loaded' : 'Product photograph unavailable'}</div>}
              {image && !brokenPhotos[photoKey] ? <button type="button" className="wholesale-enlarge" onClick={() => setZoomed(image)}>Enlarge photo</button> : null}
              {images.length > 1 ? <div className="wholesale-gallery-controls"><button type="button" onClick={() => setPhotoIndexes((current) => ({ ...current, [item.asin]: (photoIndex + images.length - 1) % images.length }))} aria-label={`Previous ${item.title} photo`}>‹ Prev</button><span>Photo {photoIndex + 1} of {images.length}</span><button type="button" onClick={() => setPhotoIndexes((current) => ({ ...current, [item.asin]: (photoIndex + 1) % images.length }))} aria-label={`Next ${item.title} photo`}>Next ›</button></div> : null}
            </div>
            <div className="wholesale-copy">
              <h2>{item.title}</h2>
              <p className="wholesale-model"><b>Model:</b> {item.model_number || 'Not listed in current record'}</p>
              <p><b>Quantity available:</b> {item.quantity_available}</p>
              <p><b>Condition:</b> Brand New / Unopened</p>
              {item.verified_retail_price != null ? <p><b>Verified retail:</b> {money(item.verified_retail_price)}</p> : <p><b>Verified retail:</b> Not available</p>}
              {item.etv_reference_only != null ? <p><b>ETV (reference only):</b> {money(item.etv_reference_only)}</p> : null}
              <p><b>Recent eBay sold price:</b> No verified comp available</p>
              <label className="wholesale-offer">Cash offer for this item<input aria-label={`Cash offer for ${item.title}`} inputMode="decimal" type="number" min="0" step="0.01" value={offers[item.asin] || ''} onChange={(event) => setOffers((current) => ({ ...current, [item.asin]: event.target.value }))} placeholder="$0.00" /></label>
              <details><summary>Product details</summary><p className="wholesale-description">{item.description || 'No description is available in the current listing.'}</p>{Object.keys(item.specifications || {}).length ? <dl>{Object.entries(item.specifications).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{String(value)}</dd></div>)}</dl> : null}</details>
            </div>
          </article>;
        })}
      </section>
      <footer className="wholesale-footer">PosterPro • Local wholesale reference catalog</footer>
      {zoomed ? <div className="wholesale-lightbox" role="dialog" aria-modal="true" aria-label="Enlarged product photograph" onClick={() => setZoomed(null)}><button type="button" onClick={() => setZoomed(null)} aria-label="Close enlarged photo">Close ✕</button><img src={zoomed} alt="Enlarged product" /></div> : null}

      <style jsx global>{`
        * { box-sizing: border-box; }
        body { margin: 0; background: #f3f4f6; color: #111827; font-family: Arial, Helvetica, sans-serif; }
        .wholesale-page { max-width: 1120px; margin: auto; padding: 0 16px 36px; }
        .wholesale-header { margin: 0 -16px 16px; padding: 24px 18px 22px; background: #111827; color: white; }
        .wholesale-brand { margin: 0 0 8px; color: #fbbf24; font-size: 12px; font-weight: 900; letter-spacing: .16em; }
        .wholesale-header h1 { max-width: 720px; margin: 0; font-size: clamp(25px, 6vw, 42px); line-height: 1.08; font-weight: 900; }
        .wholesale-subtitle { margin: 10px 0 0; color: #e5e7eb; font-size: 17px; font-weight: 700; }
        .wholesale-calculator { position: sticky; top: 0; z-index: 5; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin: 0 -4px 16px; padding: 12px; border: 1px solid #d1d5db; border-radius: 14px; background: rgba(255,255,255,.97); box-shadow: 0 6px 20px #11182714; }
        .wholesale-total { display: flex; flex-direction: column; gap: 4px; min-width: 0; font-size: 12px; color: #4b5563; }
        .wholesale-total strong { color: #111827; font-size: 18px; font-variant-numeric: tabular-nums; }
        .wholesale-total-cash strong { color: #047857; }
        .wholesale-lot { display: flex; align-items: center; gap: 8px; grid-column: span 2; font-size: 13px; font-weight: 700; }
        .wholesale-lot input, .wholesale-offer input { width: 100%; min-width: 0; border: 2px solid #9ca3af; border-radius: 9px; background: white; padding: 10px 11px; font-size: 17px; font-weight: 700; }
        .wholesale-button { border: 0; border-radius: 9px; background: #1d4ed8; color: white; padding: 11px 14px; font-size: 14px; font-weight: 800; cursor: pointer; text-transform: uppercase; }
        .wholesale-reset { background: #374151; }
        .wholesale-reference-note { grid-column: 1 / -1; margin: 0; color: #4b5563; font-size: 11px; line-height: 1.35; }
        .wholesale-actions { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 12px 0; font-weight: 800; }
        .wholesale-match-note { padding: 11px 13px; border-left: 4px solid #d97706; background: #fffbeb; color: #78350f; line-height: 1.4; }
        .wholesale-list { display: grid; gap: 14px; }
        .wholesale-card { display: grid; grid-template-columns: minmax(160px, 34%) 1fr; gap: 14px; padding: 12px; border: 1px solid #d1d5db; border-radius: 14px; background: white; }
        .wholesale-card-unselected { opacity: .68; }
        .wholesale-select { display: flex; align-items: center; gap: 9px; grid-column: 1 / -1; font-size: 14px; font-weight: 800; }
        .wholesale-select input { width: 21px; height: 21px; accent-color: #1d4ed8; }
        .wholesale-photo-wrap { position: relative; min-width: 0; }
        .wholesale-photo-button { display: flex; width: 100%; height: 100%; min-height: 190px; align-items: center; justify-content: center; border: 1px solid #e5e7eb; border-radius: 10px; background: #fff; padding: 4px; cursor: zoom-in; }
        .wholesale-photo { display: block; width: 100%; max-height: 370px; object-fit: contain; }
        .wholesale-gallery-controls { display:flex; justify-content:space-between; align-items:center; gap:6px; margin-top:7px; color:#374151; font-size:12px; font-weight:700; }
        .wholesale-gallery-controls button { border:1px solid #9ca3af; border-radius:7px; padding:6px 9px; background:white; color:#111827; font-weight:800; }
        .wholesale-photo-missing { display:flex; min-height:190px; align-items:center; justify-content:center; background:#f3f4f6; color:#6b7280; text-align:center; }
        .wholesale-enlarge { position: absolute; right: 8px; bottom: 8px; border: 0; border-radius: 7px; padding: 7px 9px; background: #111827dd; color: white; font-size: 12px; font-weight: 700; }
        .wholesale-copy { min-width: 0; }
        .wholesale-copy h2 { margin: 0 0 10px; font-size: clamp(19px, 3.8vw, 26px); line-height: 1.16; font-weight: 900; }
        .wholesale-copy > p { margin: 6px 0; font-size: 14px; line-height: 1.35; }
        .wholesale-model { overflow-wrap: anywhere; }
        .wholesale-offer { display: flex; align-items: center; gap: 10px; margin: 11px 0; font-size: 15px; font-weight: 900; }
        .wholesale-offer input { max-width: 200px; }
        details { margin-top: 12px; border-top: 1px solid #e5e7eb; padding-top: 10px; }
        summary { cursor: pointer; font-size: 15px; font-weight: 800; }
        .wholesale-description { white-space: pre-wrap; font-size: 14px; line-height: 1.5; }
        dl { margin: 8px 0 0; } dl div { display: grid; grid-template-columns: minmax(105px, 35%) 1fr; gap: 8px; padding: 5px 0; border-top: 1px solid #f3f4f6; font-size: 12px; } dt { font-weight: 800; } dd { margin: 0; overflow-wrap: anywhere; }
        .wholesale-footer { padding: 25px 0; color: #6b7280; text-align: center; font-size: 12px; }
        .wholesale-lightbox { position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; padding: 54px 12px 12px; background: #000e; }
        .wholesale-lightbox img { max-width: 100%; max-height: 100%; object-fit: contain; background: white; }
        .wholesale-lightbox button { position: absolute; top: 12px; right: 12px; border: 0; border-radius: 8px; padding: 10px 14px; background: white; color: #111827; font-weight: 800; }
        @media (max-width: 640px) { .wholesale-page { padding-inline: 10px; } .wholesale-header { margin-inline: -10px; } .wholesale-calculator { grid-template-columns: repeat(3, minmax(0, 1fr)); padding: 9px; gap: 7px; } .wholesale-total { font-size: 10px; } .wholesale-total strong { font-size: 15px; } .wholesale-lot { grid-column: 1 / -1; } .wholesale-lot input { flex: 1; } .wholesale-reset { grid-column: 1 / -1; } .wholesale-card { grid-template-columns: 1fr; gap: 9px; } .wholesale-select { grid-column: auto; } .wholesale-photo-button { min-height: 235px; } .wholesale-photo { max-height: 330px; } .wholesale-copy h2 { font-size: 22px; } }
        @media print { @page { size: auto; margin: 7mm; } body { background: white; color: black; font-family: Arial, sans-serif; } .wholesale-page { max-width: none; padding: 0; } .wholesale-header { margin: 0 0 8px; padding: 0 0 8px; background: white; color: black; border-bottom: 2px solid black; } .wholesale-brand { color: black; } .wholesale-subtitle { color: black; } .wholesale-calculator { position: static; display: flex; border: 2px solid black; border-radius: 0; box-shadow: none; } .wholesale-reference-note, .wholesale-match-note, .wholesale-actions .wholesale-button, .wholesale-select, .wholesale-enlarge, .wholesale-gallery-controls, .wholesale-footer, .wholesale-lightbox { display: none !important; } .wholesale-actions { margin: 5px 0; } .wholesale-list { display: block; } .wholesale-card { display: block; page-break-inside: avoid; margin: 0 0 12px; padding: 8px 0; border: 0; border-bottom: 1px solid black; border-radius: 0; } .wholesale-photo-wrap { float: left; width: 25%; margin: 0 12px 8px 0; } .wholesale-photo-button { min-height: 0; height: 130px; border: 1px solid black; border-radius: 0; } .wholesale-photo { max-height: 125px; filter: grayscale(1); } .wholesale-copy h2 { font-size: 17px; } .wholesale-copy > p { margin: 3px 0; font-size: 11px; } .wholesale-offer { display: block; margin: 5px 0; font-size: 12px; } .wholesale-offer input { display: inline-block; width: 160px; height: 32px; border: 2px solid black; border-radius: 0; color: black; } details > *:not(summary) { display: none; } details summary { font-size: 11px; } }
      `}</style>
    </main>
  </>;
}

export async function getServerSideProps() {
  const apiBase = process.env.POSTERPRO_INTERNAL_API_BASE || 'http://127.0.0.1:8030';
  try {
    const response = await fetch(`${apiBase}/public/stores/carriescloset/wholesale/today`);
    if (!response.ok) return { props: { initialData: null } };
    return { props: { initialData: await response.json() } };
  } catch {
    return { props: { initialData: null } };
  }
}
