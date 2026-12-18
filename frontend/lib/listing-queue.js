/**
 * Resolve the queue that the catalog API used to return this row.
 *
 * `canonical_readiness` can describe publication readiness, while
 * `queue_bucket` is the server-filtered human workflow queue. Prefer the
 * latter so the Listings page does not filter a review result a second time
 * using a different readiness calculation.
 */
export function getServerListingQueue(listing) {
  const bucket = String(listing?.queue_bucket || listing?.canonical_readiness?.queue || '').trim().toLowerCase();
  if (!bucket) return '';
  return ({ needs_attention: 'attention', needs_review: 'review', processing: 'processing', ready: 'ready' })[bucket] || bucket;
}
