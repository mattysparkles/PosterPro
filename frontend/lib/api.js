const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "/api";

function frontendOrigin() {
  if (typeof window !== "undefined" && window.location?.origin) return window.location.origin;
  return process.env.NEXT_PUBLIC_APP_ORIGIN || "http://127.0.0.1:3030";
}

// NEXT_PUBLIC_API_BASE is sometimes a same-origin path ("/api") in immutable
// builds. Always give URL a base so those builds work the same as absolute API
// base configurations.
export function resolveApiUrl(path, origin = frontendOrigin()) {
  return new URL(path, origin);
}

const DEFAULT_TIMEOUT_MS = Number(process.env.NEXT_PUBLIC_API_TIMEOUT_MS || 15000);

function formatApiErrorMessage(detail, fallback) {
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }
  if (detail && typeof detail === "object") {
    const parts = [];
    if (typeof detail.message === "string" && detail.message.trim()) parts.push(detail.message.trim());
    if (typeof detail.error === "string" && detail.error.trim() && detail.error !== detail.message) parts.push(detail.error.trim());
    if (typeof detail.status === "string" && detail.status.trim()) parts.push(`status: ${detail.status.trim()}`);
    if (detail.persisted_status) parts.push(`persisted_status: ${String(detail.persisted_status)}`);
    if (detail.expected_status) parts.push(`expected_status: ${String(detail.expected_status)}`);
    if (!parts.length) {
      try {
        return JSON.stringify(detail);
      } catch (error) {
        return String(detail);
      }
    }
    return parts.join(" | ");
  }
  return fallback;
}

export async function jsonFetch(url, options = {}) {
  const controller = new AbortController();
  const externalSignal = options.signal;
  const abortFromCaller = () => controller.abort();
  if (externalSignal?.aborted) controller.abort();
  else externalSignal?.addEventListener('abort', abortFromCaller, { once: true });
  const timeoutMs = Number(options.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  const timeoutId = Number.isFinite(timeoutMs) && timeoutMs > 0
    ? setTimeout(() => controller.abort(), timeoutMs)
    : null;
  let response;
  try {
    response = await fetch(url, {
      ...options,
      credentials: "include",
      signal: controller.signal,
    });
  } catch (error) {
    if (timeoutId) clearTimeout(timeoutId);
    if (error?.name === "AbortError") {
      externalSignal?.removeEventListener('abort', abortFromCaller);
      if (externalSignal?.aborted) throw error;
      throw new Error("Request timed out. Please retry.");
    }
    externalSignal?.removeEventListener('abort', abortFromCaller);
    throw error;
  }
  if (timeoutId) clearTimeout(timeoutId);
  externalSignal?.removeEventListener('abort', abortFromCaller);
  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json")
    ? await response.json()
    : null;
  const text = data ? "" : await response.text();
  if (!response.ok) {
    const message = formatApiErrorMessage(
      data?.detail ?? data?.message,
      text || `Request failed (${response.status} ${response.statusText})`,
    );
    throw new Error(
      message
    );
  }
  return data;
}

const API_BASE_FOR_MERCARI_TAXONOMY = process.env.NEXT_PUBLIC_API_BASE || "/api";
export function fetchMercariTaxonomyStatus() {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/status`);
}

export async function importMercariOfficialWorkbook(templateFile) {
  const form = new FormData();
  form.append('template', templateFile);
  const response = await fetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/official-workbook`, { method: 'POST', body: form, credentials: 'same-origin' });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : data.detail?.message || `Mercari reference import failed (${response.status}).`);
  return data;
}

export function searchOperatorMercariCategories(query = '', options = {}) {
  const params = new URLSearchParams({ q: query, limit: String(options.limit || 30) });
  if (options.leavesOnly) params.set('leaves_only', 'true');
  return jsonFetch(`${API_BASE}/mercari-taxonomy/categories?${params}`);
}

export function fetchMercariSpreadsheetReadiness() {
  return jsonFetch(`${API_BASE}/mercari/spreadsheet/readiness`);
}

export async function exportMercariSpreadsheet(templateFile, listingIds) {
  const form = new FormData();
  form.append('template', templateFile);
  form.append('listing_ids', JSON.stringify(listingIds));
  const response = await fetch(`${API_BASE}/mercari/spreadsheet/export`, { method: 'POST', body: form, credentials: 'same-origin' });
  if (!response.ok) {
    let message = `Spreadsheet export failed (${response.status}).`;
    try { const data = await response.json(); message = typeof data.detail === 'string' ? data.detail : data.detail?.message || JSON.stringify(data.detail || data); } catch (_) {}
    throw new Error(message);
  }
  return { blob: await response.blob(), count: Number(response.headers.get('X-PosterPro-Exported-Rows') || 0), listingIds: response.headers.get('X-PosterPro-Listing-IDs') || '' };
}

export function fetchMarketplaceTaxonomyRegistryStatus() {
  return jsonFetch(`${API_BASE}/taxonomy-registry/status`);
}

export function fetchInventoryTaxonomyCohorts(limit = 30) {
  return jsonFetch(`${API_BASE}/taxonomy-mappings/inventory-cohorts?limit=${encodeURIComponent(limit)}`);
}

export function fetchInventoryCohortTaxonomyCandidates(cohortKey) {
  return jsonFetch(`${API_BASE}/taxonomy-mappings/inventory-cohorts/candidates`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cohort_key: cohortKey }), timeoutMs: 30000,
  });
}

export function searchMarketplaceTaxonomyRegistry(marketplace, query = '', options = {}) {
  const params = new URLSearchParams({ q: query, limit: String(options.limit || 100) });
  if (options.versionId) params.set('version_id', options.versionId);
  if (options.leavesOnly) params.set('leaves_only', 'true');
  return jsonFetch(`${API_BASE}/taxonomy-registry/${encodeURIComponent(marketplace)}/categories?${params}`);
}

export function synchronizeMarketplaceTaxonomyRegistry(marketplaces = ['ebay', 'mercari', 'facebook']) {
  return jsonFetch(`${API_BASE}/admin/taxonomy-registry/synchronize`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ marketplaces }), timeoutMs: 60000,
  });
}

export function refreshOfficialEbayTaxonomy(marketplaces = ['EBAY_US', 'EBAY_MOTORS_US']) {
  return jsonFetch(`${API_BASE}/admin/taxonomy-registry/ebay/refresh`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ marketplaces, refresh_aspects: true }), timeoutMs: 180000,
  });
}

export function fetchTaxonomyCandidates(canonicalConcept, productEvidence = [], marketplaces = ['ebay', 'mercari', 'facebook']) {
  return jsonFetch(`${API_BASE}/taxonomy-registry/candidates`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ canonical_concept: canonicalConcept, product_evidence: productEvidence, marketplaces, limit_per_marketplace: 5 }),
  });
}

export function saveCanonicalTaxonomyConcept(payload) {
  return jsonFetch(`${API_BASE}/taxonomy-mappings/concepts`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
}

export function fetchCanonicalTaxonomyCandidates(conceptId, marketplaces = ['ebay', 'mercari', 'facebook']) {
  const params = new URLSearchParams({ marketplaces: marketplaces.join(','), limit: '5' });
  return jsonFetch(`${API_BASE}/taxonomy-mappings/concepts/${encodeURIComponent(conceptId)}/candidates?${params}`);
}

export function confirmCanonicalTaxonomyMapping(conceptId, payload) {
  return jsonFetch(`${API_BASE}/taxonomy-mappings/concepts/${encodeURIComponent(conceptId)}/mappings`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
}

export function applyConfirmedTaxonomyMappingToCohort(payload) {
  return jsonFetch(`${API_BASE}/taxonomy-mappings/apply-confirmed-cohort`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function createMarketplaceCategorySuggestionJob(payload) {
  return jsonFetch(`${API_BASE}/taxonomy-category-suggestion-jobs`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
}

export function fetchMarketplaceCategorySuggestionJob(jobId) {
  return jsonFetch(`${API_BASE}/taxonomy-category-suggestion-jobs/${encodeURIComponent(jobId)}`);
}

export function fetchCanonicalTaxonomyConcept(conceptId) {
  return jsonFetch(`${API_BASE}/taxonomy-mappings/concepts/${encodeURIComponent(conceptId)}`);
}
export function searchMercariTaxonomy(query = "", options = {}) {
  const params = new URLSearchParams({ q: query, leaves_only: String(Boolean(options.leavesOnly)), limit: String(options.limit || 50) });
  if (options.versionId) params.set("version_id", options.versionId);
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/categories?${params}`);
}
export function importMercariTaxonomy(payload, options = {}) {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/imports`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ payload, ...options }),
  });
}
export function resolveMercariTaxonomy(body) {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/resolve`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}
export function queueMercariTaxonomyDiagnostic(categoryPath) {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/browser-extension/diagnostics/mercari`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ category_path: categoryPath }),
  });
}
export function fetchMercariDiagnostic(jobId) {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/browser-extension/diagnostics/${jobId}`);
}
export function verifyMercariTaxonomyPath(body) {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/verify`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}
export function approveMercariTaxonomyMapping(body) {
  return jsonFetch(`${API_BASE_FOR_MERCARI_TAXONOMY}/admin/mercari-taxonomy/mappings`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

// Physical inventory / manifest reconciliation. Keeping these calls here
// makes the operator workflow testable and keeps page code from rebuilding
// request details (especially idempotency headers) ad hoc.
// Additive Shelf Census API; shares the existing authenticated JSON transport.
export async function censusApi(path, options = {}) {
  return jsonFetch(`${API_BASE}/inventory/census${path}`, options);
}

export async function fetchInventoryTotes() {
  return jsonFetch(`${API_BASE}/inventory/totes`);
}

export async function ensurePermanentInventoryTotePages() {
  return jsonFetch(`${API_BASE}/inventory/totes/permanent-pages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
}

export async function fetchInventoryTote(code) {
  return jsonFetch(`${API_BASE}/inventory/totes/${encodeURIComponent(code)}`);
}

export async function findInventoryItem(query) {
  return jsonFetch(`${API_BASE}/inventory/find?query=${encodeURIComponent(query)}`);
}

export async function moveInventoryStock(body, operationId) {
  return jsonFetch(`${API_BASE}/inventory/stock/move`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': operationId },
    body: JSON.stringify(body),
  });
}

export async function createInventoryTote(body) {
  return jsonFetch(`${API_BASE}/inventory/totes`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export async function createInventoryTotesBulk(body) {
  return jsonFetch(`${API_BASE}/inventory/totes/bulk`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export async function fetchInventoryPackages() {
  return jsonFetch(`${API_BASE}/inventory/packages`);
}

export async function createInventoryPackage(body) {
  return jsonFetch(`${API_BASE}/inventory/packages`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export async function fetchInventoryPackage(code) {
  return jsonFetch(`${API_BASE}/inventory/packages/${encodeURIComponent(code)}`);
}

export async function queueInventoryPackageLabel(code, body) {
  return jsonFetch(`${API_BASE}/inventory/packages/${encodeURIComponent(code)}/label`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export async function fetchManifestHistory() {
  return jsonFetch(`${API_BASE}/inventory/manifests`);
}

export async function fetchManifestImport(manifestId) {
  return jsonFetch(`${API_BASE}/inventory/manifests/${encodeURIComponent(manifestId)}`);
}

export async function previewManifestImport({ toteCode, duplicatePolicy, file, operationId }) {
  const body = new FormData();
  body.append('file', file);
  return jsonFetch(`${API_BASE}/inventory/manifests/preview?tote_code=${encodeURIComponent(toteCode)}&duplicate_policy=${encodeURIComponent(duplicatePolicy)}`, {
    method: 'POST', body, headers: operationId ? { 'Idempotency-Key': operationId } : {},
  });
}

export async function importManifest({ toteCode, duplicatePolicy, file, operationId }) {
  const body = new FormData();
  body.append('file', file);
  return jsonFetch(`${API_BASE}/inventory/manifests/import?tote_code=${encodeURIComponent(toteCode)}&duplicate_policy=${encodeURIComponent(duplicatePolicy)}`, {
    method: 'POST', body, headers: operationId ? { 'Idempotency-Key': operationId } : {},
  });
}

export async function reconcileManifestEntry({ manifestId, entryId, action, quantity, sourceLocationKey, operationId }) {
  return jsonFetch(`${API_BASE}/inventory/manifests/${encodeURIComponent(manifestId)}/entries/${encodeURIComponent(entryId)}/reconcile`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(operationId ? { 'Idempotency-Key': operationId } : {}) },
    body: JSON.stringify({ action, quantity, source_location_key: sourceLocationKey || null }),
  });
}

export async function fetchCurrentUser() {
  return jsonFetch(`${API_BASE}/auth/me`);
}

export async function updateCurrentUser(body) {
  return jsonFetch(`${API_BASE}/auth/me`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchOptionPresets() {
  return jsonFetch(`${API_BASE}/variants/presets`);
}

export async function createOptionPreset(body) {
  return jsonFetch(`${API_BASE}/variants/presets`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

export async function fetchListingVariants(listingId) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/variants`);
}

export async function saveListingVariants(listingId, body) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/variants`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

export async function fetchSettingsPanels() {
  return jsonFetch(`${API_BASE}/auth/settings/panels`);
}

export async function updateServerSettings(body) {
  return jsonFetch(`${API_BASE}/auth/settings/server`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function updateHostedPages(body) {
  return jsonFetch(`${API_BASE}/auth/settings/hosted-pages`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function importHostedPageTheme(body) {
  return jsonFetch(`${API_BASE}/auth/settings/hosted-pages/import-theme`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function publishHostedPages(body) {
  return jsonFetch(`${API_BASE}/auth/settings/hosted-pages/publish`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function registerUser(body) {
  return jsonFetch(`${API_BASE}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function loginUser(body) {
  return jsonFetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function logoutUser() {
  return jsonFetch(`${API_BASE}/auth/logout`, {
    method: "POST",
  });
}

export async function forgotPassword(body) {
  return jsonFetch(`${API_BASE}/auth/password/forgot`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function resetPassword(body) {
  return jsonFetch(`${API_BASE}/auth/password/reset`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function changePassword(body) {
  return jsonFetch(`${API_BASE}/auth/password/change`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function updateSessionViewMode(viewAsRegular) {
  return jsonFetch(`${API_BASE}/auth/session/view-mode`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ view_as_regular: viewAsRegular }),
  });
}

export async function fetchListings(options = {}) {
  // The unified catalog may contain a large recovery/import history.  This
  // request is paged in the workspace so it cannot block rendering on every
  // historical record. Callers without page options retain the legacy shape.
  const params = new URLSearchParams();
  if (options.page) params.set('page', String(options.page));
  if (options.pageSize) params.set('page_size', String(options.pageSize));
  if (options.sourceType && options.sourceType !== 'all') params.set('source_type', options.sourceType);
  if (options.marketplace && options.marketplace !== 'all') params.set('marketplace', options.marketplace);
  if (options.readiness && options.readiness !== 'all') params.set('readiness', options.readiness);
  if (options.queue && options.queue !== 'all') params.set('queue', options.queue);
  if (options.search) params.set('search', options.search);
  if (options.sortBy) params.set('sort_by', options.sortBy);
  if (options.sortDir) params.set('sort_dir', options.sortDir);
  if (options.summaryOnly) params.set('summary_only', 'true');
  if (options.includeAggregates === false) params.set('include_aggregates', 'false');
  const suffix = params.toString() ? `?${params.toString()}` : '';
  return jsonFetch(`${API_BASE}/listings${suffix}`, { timeoutMs: 60000, signal: options.signal });
}

export async function fetchPublicStorefrontListings(options = {}) {
  const params = new URLSearchParams();
  if (options.page) params.set('page', String(options.page));
  if (options.pageSize) params.set('page_size', String(options.pageSize));
  if (options.search) params.set('search', options.search);
  if (options.sortBy) params.set('sort_by', options.sortBy);
  if (options.sortDir) params.set('sort_dir', options.sortDir);
  const suffix = params.toString() ? `?${params.toString()}` : '';
  return jsonFetch(`${API_BASE}/public/storefront/listings${suffix}`, { timeoutMs: 30000 });
}

export async function fetchStorefrontSettings() {
  return jsonFetch(`${API_BASE}/storefront/settings`);
}

export async function saveStorefrontSettings(body) {
  return jsonFetch(`${API_BASE}/storefront/settings`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export async function fetchStorefrontOrders(status) {
  const suffix = status ? `?status=${encodeURIComponent(status)}` : '';
  return jsonFetch(`${API_BASE}/storefront/orders${suffix}`);
}

export async function confirmStorefrontOrderPayment(orderId) {
  return jsonFetch(`${API_BASE}/storefront/orders/${encodeURIComponent(orderId)}/confirm-payment`, { method: 'POST' });
}

export async function rejectStorefrontOrderPayment(orderId) {
  return jsonFetch(`${API_BASE}/storefront/orders/${encodeURIComponent(orderId)}/reject-payment`, { method: 'POST' });
}

export async function updateStorefrontOrderShipment(orderId, body) {
  return jsonFetch(`${API_BASE}/storefront/orders/${encodeURIComponent(orderId)}/shipment`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

export async function fetchIntakeSettings() {
  return jsonFetch(`${API_BASE}/intake/settings`);
}

export async function updateIntakeSettings(body) {
  return jsonFetch(`${API_BASE}/intake/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function setIntakeDraftingPaused(settings, paused) {
  return updateIntakeSettings({
    ...(settings || {}),
    drafting_paused: Boolean(paused),
  });
}

export async function fetchIntakeSessions() {
  return jsonFetch(`${API_BASE}/intake/sessions`);
}

export async function createIntakeSession(body) {
  return jsonFetch(`${API_BASE}/intake/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function createIntakeSlate(body) {
  return jsonFetch(`${API_BASE}/intake/slates`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function analyzeVoiceIntake(body) {
  return jsonFetch(`${API_BASE}/intake/voice/analyze`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function transcribeVoiceIntake(body) {
  return jsonFetch(`${API_BASE}/intake/voice/transcribe`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Persist a voice capture after its Slate boundary/capture group exists. */
export async function attachIntakeSlateVoiceNote(slateId, body) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/voice-notes`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function attachIntakeSlatePhoto(slateId, file, clientEventId = null) {
  const body = new FormData();
  body.append('photo', file);
  if (clientEventId) body.append('client_event_id', String(clientEventId));
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/photos`, { method: 'POST', body });
}

export async function retryIntakeSlateBridgeUpload(slateId) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/bridge-upload`, {
    method: "POST",
  });
}

export async function printIntakeLabel(slateId) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/label/print`, {
    method: "POST",
  });
}

export async function markIntakeLabelWrittenOnBox(slateId) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/label/write-on-box`, {
    method: "POST",
  });
}

export async function assignSlateBin(slateId, binCode) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/bin`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ bin_code: binCode }) });
}

export async function fetchSlateBinHistory(slateId) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}/bin/history`);
}

export async function fetchPublicScannedItem(token) {
  return jsonFetch(`${API_BASE}/intake/public/item/${encodeURIComponent(token)}`);
}

export async function fetchPublicScannedBin(token) {
  return jsonFetch(`${API_BASE}/intake/public/bin/${encodeURIComponent(token)}`);
}

export async function fetchGooglePhotosStatus() {
  return jsonFetch(`${API_BASE}/intake/google-photos/status`);
}

export async function fetchGooglePhotosAuthUrl() {
  return jsonFetch(`${API_BASE}/intake/google-photos/auth/url`);
}

export function getGooglePhotosConnectUrl() {
  return `${API_BASE}/intake/google-photos/connect`;
}

export async function startGooglePhotosOAuth() {
  const payload = await fetchGooglePhotosAuthUrl();
  const authUrl = String(payload?.auth_url || '').trim();
  if (!authUrl) {
    throw new Error('Google Photos OAuth URL was not returned by the server.');
  }
  return payload;
}

export async function updateIntakeSlate(slateId, body) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchIntakeSlate(slateId) {
  return jsonFetch(`${API_BASE}/intake/slates/${slateId}`);
}

export async function fetchIntakeQueue() {
  return jsonFetch(`${API_BASE}/intake/queue`);
}

export async function runIntakeMonitor() {
  return jsonFetch(`${API_BASE}/intake/monitor/run`, {
    method: "POST",
  });
}

export async function syncIntakeAlbumTruth() {
  return jsonFetch(`${API_BASE}/intake/monitor/sync-current`, {
    method: "POST",
    timeoutMs: 0,
  });
}

export async function reconcileIntakeTimeline(body = {}) {
  return jsonFetch(`${API_BASE}/intake/timeline/reconcile`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    timeoutMs: 0,
  });
}

export async function runIntakeIntegrityScan() {
  return jsonFetch(`${API_BASE}/intake/integrity-scan`, { method: "POST" });
}

export async function fetchIntakeTimeline({ limit = 500, offset = 0, order = "oldest", jumpGroup, jumpPhoto } = {}) {
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset), order: String(order) });
  if (jumpGroup != null) query.set("jump_group", String(jumpGroup));
  if (jumpPhoto) query.set("jump_photo", String(jumpPhoto));
  // Timeline reconstruction can legitimately take longer on large, late-arrival
  // archives. Do not convert a slow read into a false "timeline failed" state;
  // mutations remain separately bounded by their own request paths.
  return jsonFetch(`${API_BASE}/intake/timeline?${query.toString()}`, { timeoutMs: 0 });
}
export async function fetchTimelineGooglePhotos(albumUrl) {
  return jsonFetch(`${API_BASE}/intake/timeline/google-photos/photos?album_url=${encodeURIComponent(albumUrl)}`);
}
export async function insertTimelineGooglePhoto(body) {
  return jsonFetch(`${API_BASE}/intake/timeline/photos/google`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}
export async function uploadTimelinePhoto(file, { after, before } = {}) {
  const body = new FormData();
  body.append("photo", file);
  if (after != null) body.append("after", String(after));
  if (before != null) body.append("before", String(before));
  return jsonFetch(`${API_BASE}/intake/timeline/photos/upload`, { method: "POST", body });
}

export async function createRetroactiveSlate(body) {
  return jsonFetch(`${API_BASE}/intake/slates/retroactive`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

export async function assignIntakeUnassignedPhotos(body) {
  return jsonFetch(`${API_BASE}/intake/unassigned/assign`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function applyIntakePhotoBoundaries(body) {
  return jsonFetch(`${API_BASE}/intake/photos/boundaries/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    timeoutMs: 0,
  });
}

export async function draftIntakeBatch(batchId, body = {}) {
  return jsonFetch(`${API_BASE}/intake/batches/${batchId}/draft`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function updateIntakePhoto(photoId, body) {
  return jsonFetch(`${API_BASE}/intake/photos/${photoId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function splitIntakeBatch(batchId, body) {
  return jsonFetch(`${API_BASE}/intake/batches/${batchId}/split`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function mergeIntakeBatches(body) {
  return jsonFetch(`${API_BASE}/intake/batches/merge`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function buildIntakeExportUrl() {
  return `${API_BASE}/intake/export.csv`;
}

export async function backfillVineListingImages(options = {}) {
  const url = new URL(`${API_BASE}/listings/vine/backfill-images`, window.location.origin);
  if (options.includeArchived != null) url.searchParams.set("include_archived", String(Boolean(options.includeArchived)));
  if (options.forceRefresh != null) url.searchParams.set("force_refresh", String(Boolean(options.forceRefresh)));
  if (options.strictMatch != null) url.searchParams.set("strict_match", String(Boolean(options.strictMatch)));
  if (options.onlyMissingImages != null) url.searchParams.set("only_missing_images", String(Boolean(options.onlyMissingImages)));
  if (options.sinceOrderDate) url.searchParams.set("since_order_date", String(options.sinceOrderDate));
  if (Number.isFinite(Number(options.limit))) url.searchParams.set("limit", String(Number(options.limit)));
  if (Array.isArray(options.listingIds) && options.listingIds.length) {
    options.listingIds.forEach((listingId) => {
      if (Number.isFinite(Number(listingId))) {
        url.searchParams.append("listing_ids", String(Number(listingId)));
      }
    });
  }
  return jsonFetch(url.toString().replace(window.location.origin, ""), {
    method: "POST",
  });
}

export async function refreshVineListingMetadata(options = {}) {
  const url = new URL(`${API_BASE}/listings/vine/refresh-metadata`, window.location.origin);
  if (options.includeArchived != null) url.searchParams.set("include_archived", String(Boolean(options.includeArchived)));
  if (options.sinceOrderDate) url.searchParams.set("since_order_date", String(options.sinceOrderDate));
  if (Number.isFinite(Number(options.limit))) url.searchParams.set("limit", String(Number(options.limit)));
  return jsonFetch(url.toString().replace(window.location.origin, ""), {
    method: "POST",
  });
}

export async function repairAllVineListingImages(options = {}) {
  const url = new URL(`${API_BASE}/listings/vine/repair-all-images`, window.location.origin);
  if (options.includeArchived != null) url.searchParams.set("include_archived", String(Boolean(options.includeArchived)));
  if (options.forceRefresh != null) url.searchParams.set("force_refresh", String(Boolean(options.forceRefresh)));
  if (options.useBridgeSession != null) url.searchParams.set("use_bridge_session", String(Boolean(options.useBridgeSession)));
  if (options.onlyMissingImages != null) url.searchParams.set("only_missing_images", String(Boolean(options.onlyMissingImages)));
  if (Number.isFinite(Number(options.limit))) url.searchParams.set("limit", String(Number(options.limit)));
  if (Number.isFinite(Number(options.chunkSize))) url.searchParams.set("chunk_size", String(Number(options.chunkSize)));
  return jsonFetch(url.toString().replace(window.location.origin, ""), {
    method: "POST",
  });
}

export async function fetchListingPage(params = {}) {
  const url = resolveApiUrl(`${API_BASE}/listings`);
  if (params.page) url.searchParams.set("page", String(params.page));
  if (params.pageSize) url.searchParams.set("page_size", String(params.pageSize));
  if (params.sourceType && params.sourceType !== "all") url.searchParams.set("source_type", params.sourceType);
  if (params.queue && params.queue !== "all") url.searchParams.set("queue", params.queue);
  if (params.search) url.searchParams.set("search", params.search);
  if (params.sortBy) url.searchParams.set("sort_by", params.sortBy);
  if (params.sortDir) url.searchParams.set("sort_dir", params.sortDir);
  return jsonFetch(url.toString());
}

export async function fetchListing(id) {
  return jsonFetch(`${API_BASE}/listings/${id}`);
}

export async function fetchListingSelectionFinancials(listingIds = [], marketplace = null) {
  const params = new URLSearchParams();
  [...new Set((listingIds || []).map((id) => Number(id)).filter((id) => Number.isInteger(id) && id > 0))].forEach((id) => {
    params.append('listing_ids', String(id));
  });
  if (marketplace) params.set('marketplace', String(marketplace));
  return jsonFetch(`${API_BASE}/listings/selection-financials?${params.toString()}`, { timeoutMs: 30000 });
}

export async function createListing(body) {
  return jsonFetch(`${API_BASE}/listings`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchCrosspostPreview(id, marketplaces = []) {
  const url = resolveApiUrl(`${API_BASE}/listings/${id}/crosspost-preview`);
  if (marketplaces.length) {
    url.searchParams.set("marketplaces", marketplaces.join(","));
  }
  return jsonFetch(url.toString());
}

export async function queueCrosspostJob(id, body) {
  return jsonFetch(`${API_BASE}/listings/${id}/crosspost-jobs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchCrosspostJobs(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/crosspost-jobs`);
}

export async function searchEbayCategories(query, options = {}) {
  const params = new URLSearchParams({ q: String(query || "") });
  if (options.treeIds?.length) params.set("tree_ids", options.treeIds.join(","));
  return jsonFetch(`${API_BASE}/ebay/taxonomy/suggestions?${params.toString()}`);
}
export async function browseEbayCategories(parentCategoryId = "", options = {}) {
  const params = new URLSearchParams();
  if (parentCategoryId) params.set("parent_category_id", String(parentCategoryId));
  if (options.treeId != null) params.set("tree_id", String(options.treeId));
  const query = params.toString() ? `?${params.toString()}` : "";
  return jsonFetch(`${API_BASE}/ebay/taxonomy/browse${query}`);
}
export async function fetchEbayCategoryAspects(categoryId, options = {}) {
  const params = new URLSearchParams({ category_id: String(categoryId) });
  if (options.marketplace) params.set("marketplace", String(options.marketplace));
  if (options.treeId != null) params.set("tree_id", String(options.treeId));
  if (options.treeVersion) params.set("tree_version", String(options.treeVersion));
  return jsonFetch(`${API_BASE}/ebay/taxonomy/aspects?${params.toString()}`);
}
export async function classifyTimelineAssets(photoIds, classification) { return jsonFetch(`${API_BASE}/intake/timeline/classify`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_ids: photoIds, classification }) }); }
export async function deleteTimelineAsset(photoId) { return jsonFetch(`${API_BASE}/intake/timeline/assets/${encodeURIComponent(photoId)}`, { method: 'DELETE' }); }
export async function deleteTimelineAssets(assetIds) { return jsonFetch(`${API_BASE}/intake/timeline/assets/bulk-delete`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ asset_ids: assetIds }) }); }
export async function setTimelinePrimary(photoId, options = {}) { return jsonFetch(`${API_BASE}/intake/timeline/primary`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_id: photoId, clear: Boolean(options.clear) }) }); }
export async function resetTimelineClassifications(options = {}) { return jsonFetch(`${API_BASE}/intake/timeline/reset-classifications`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(options) }); }
export async function reprioritizeCorrectionJob(jobId, priority) { return jsonFetch(`${API_BASE}/marketplace-jobs/correction-jobs/${jobId}/priority`, { method: 'PATCH', body: JSON.stringify({ priority }) }); }

export async function createMarketplaceImportJob(body) {
  return jsonFetch(`${API_BASE}/imports/marketplaces/jobs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function bulkImportMarketplaces(body = {}) {
  // The compatibility route fans one operator action into durable, per-market
  // jobs.  It prevents an all-marketplace request from being mistaken for one
  // malformed import payload.
  return jsonFetch(`${API_BASE}/imports/marketplaces/bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchMarketplaceImportJobs() {
  return jsonFetch(`${API_BASE}/imports/marketplaces/jobs`);
}

export async function fetchMarketplaceJobsOverview(options = {}) {
  const url = new URL(`${API_BASE}/marketplace-jobs/overview`, window.location.origin);
  if (Number.isFinite(Number(options.limit))) {
    url.searchParams.set("limit", String(Number(options.limit)));
  }
  if (options.compact != null) {
    url.searchParams.set("compact", String(Boolean(options.compact)));
  }
  return jsonFetch(url.toString().replace(window.location.origin, ""));
}

export async function fetchProcessingHealth() {
  return jsonFetch(`${API_BASE}/processing/health`);
}

export async function fetchMediaRetentionQueue(options = {}) {
  const params = new URLSearchParams();
  if (options.status) params.set("status", String(options.status));
  if (Number.isFinite(Number(options.limit))) params.set("limit", String(Number(options.limit)));
  const suffix = params.toString() ? `?${params.toString()}` : "";
  return jsonFetch(`${API_BASE}/listings/media-retention${suffix}`);
}

export async function fetchProcessingBlockers(reason, limit = 100) {
  const params = new URLSearchParams({ reason: String(reason || ""), limit: String(limit) });
  return jsonFetch(`${API_BASE}/processing/blockers?${params.toString()}`);
}

export async function fetchProcessNotifications(options = {}) {
  const url = new URL(`${API_BASE}/notifications`, window.location.origin);
  url.searchParams.set("limit", String(Number.isFinite(Number(options.limit)) ? Number(options.limit) : 20));
  url.searchParams.set("unread_only", options.unreadOnly ? "1" : "0");
  url.searchParams.set("offset", String(Number.isFinite(Number(options.offset)) ? Number(options.offset) : 0));
  return jsonFetch(url.toString().replace(window.location.origin, ""));
}

export async function markProcessNotificationRead(notificationId) {
  return jsonFetch(`${API_BASE}/notifications/${notificationId}/read`, {
    method: "POST",
  });
}

export async function markAllProcessNotificationsRead() {
  return jsonFetch(`${API_BASE}/notifications/read-all`, {
    method: "POST",
  });
}

export async function bulkProcessNotifications(notificationIds, action, options = {}) {
  return jsonFetch(`${API_BASE}/notifications/bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notification_ids: notificationIds, action, select_all: Boolean(options.selectAll) }),
  });
}

export async function bulkRequeueMarketplaceJobs({ statuses = ["failed"], jobTypes = ["crosspost", "import"] } = {}) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bulk-requeue`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ statuses, job_types: jobTypes }),
  });
}
export async function controlMarketplaceJobs(body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/control`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchCrosspostJob(jobId) {
  return jsonFetch(`${API_BASE}/marketplace-crosspost-jobs/${jobId}`);
}

export async function bulkQueueMarketplaceCrossposts(body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bulk-crosspost`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
}

export async function fetchMarketplaceRoutingRules() {
  return jsonFetch(`${API_BASE}/marketplace-routing/rules`);
}

export async function saveMarketplaceRoutingRules(rules) {
  return jsonFetch(`${API_BASE}/marketplace-routing/rules`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rules: Array.isArray(rules) ? rules : [] }),
  });
}

export async function fetchAssistedMarketplaceJobs() {
  return jsonFetch(`${API_BASE}/assisted-marketplace-jobs`);
}

export async function fetchAssistedMarketplaceJob(jobId) {
  return jsonFetch(`${API_BASE}/assisted-marketplace-jobs/${jobId}`);
}

export async function confirmAssistedMarketplaceJobResult(jobId, result) {
  return jsonFetch(`${API_BASE}/assisted-marketplace-jobs/${jobId}/confirm-result`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(result || {}),
  });
}

export async function fetchMarketplaceImportJob(jobId) {
  return jsonFetch(`${API_BASE}/marketplace-import-jobs/${jobId}`);
}

export async function retryCrosspostJob(jobId) {
  return jsonFetch(`${API_BASE}/marketplace-crosspost-jobs/${jobId}/retry`, {
    method: "POST",
  });
}

export async function cancelCrosspostJob(jobId) {
  return jsonFetch(`${API_BASE}/marketplace-crosspost-jobs/${jobId}/cancel`, {
    method: "POST",
  });
}

export async function retryMarketplaceImportJob(jobId) {
  return jsonFetch(`${API_BASE}/marketplace-import-jobs/${jobId}/retry`, {
    method: "POST",
  });
}

export async function cancelMarketplaceImportJob(jobId) {
  return jsonFetch(`${API_BASE}/marketplace-import-jobs/${jobId}/cancel`, {
    method: "POST",
  });
}

export function buildBridgeAssetUrl(assetId) {
  return `${API_BASE}/marketplace-jobs/bridge-assets/${encodeURIComponent(assetId)}`;
}

export async function runAutomationBridgeSmokeTest() {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-smoke-test`, {
    method: "POST",
  });
}

export async function fetchBridgeAccounts(marketplace) {
  const url = resolveApiUrl(`${API_BASE}/marketplace-jobs/bridge-accounts`);
  if (marketplace) {
    url.searchParams.set("marketplace", marketplace);
  }
  return jsonFetch(url.toString());
}

export async function fetchMarketplaceExtensionDevices(currentDeviceId) {
  const url = resolveApiUrl(`${API_BASE}/browser-extension/devices`);
  if (currentDeviceId) url.searchParams.set('current_device_id', String(currentDeviceId));
  return jsonFetch(url.toString());
}

export async function createTaxonomyTestSession(body) {
  return jsonFetch(`${API_BASE}/taxonomy-test/sessions`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

export async function fetchTaxonomyTestSessions() {
  return jsonFetch(`${API_BASE}/taxonomy-test/sessions`);
}

export async function cancelTaxonomyTestSession(sessionId) {
  return jsonFetch(`${API_BASE}/taxonomy-test/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
}

export async function createTaxonomyTestJob(body) {
  return jsonFetch(`${API_BASE}/taxonomy-test/authorized-jobs`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

export async function fetchTaxonomyTestJobs(limit = 20) {
  return jsonFetch(`${API_BASE}/taxonomy-test/jobs?limit=${encodeURIComponent(limit)}`);
}

export async function cancelTaxonomyTestJob(jobId) {
  return jsonFetch(`${API_BASE}/taxonomy-test/jobs/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
}

export async function createMarketplaceExtensionPairingCode(deviceName = 'PosterPro browser') {
  return jsonFetch(`${API_BASE}/browser-extension/pairing-codes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ device_name: deviceName }),
  });
}

export async function revokeMarketplaceExtensionDevice(deviceId) {
  return jsonFetch(`${API_BASE}/browser-extension/devices/${encodeURIComponent(deviceId)}`, { method: 'DELETE' });
}

export async function upsertBridgeAccount(marketplace, accountKey, body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-accounts/${encodeURIComponent(marketplace)}/${encodeURIComponent(accountKey)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function updateBridgeAccountSession(marketplace, accountKey, body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-accounts/${encodeURIComponent(marketplace)}/${encodeURIComponent(accountKey)}/session`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function connectBridgeAccount(marketplace, accountKey, body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-accounts/${encodeURIComponent(marketplace)}/${encodeURIComponent(accountKey)}/connect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function startBridgeAccountConnectSession(marketplace, accountKey, body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-accounts/${encodeURIComponent(marketplace)}/${encodeURIComponent(accountKey)}/connect/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchBridgeConnectSession(connectSessionId) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-connect-sessions/${encodeURIComponent(connectSessionId)}`);
}

export function buildBridgeDesktopFrameUrl(connectSessionId, cacheKey = Date.now()) {
  return `${API_BASE}/marketplace-jobs/bridge-connect-sessions/${encodeURIComponent(connectSessionId)}/desktop-frame?ts=${encodeURIComponent(cacheKey)}`;
}

export async function sendBridgeDesktopAction(connectSessionId, action, body) {
  return jsonFetch(`${API_BASE}/marketplace-jobs/bridge-connect-sessions/${encodeURIComponent(connectSessionId)}/desktop-actions/${encodeURIComponent(action)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function buildBridgeDesktopWebsocketUrl(websocketPath, token) {
  const apiUrl = resolveApiUrl(API_BASE);
  const basePath = apiUrl.pathname.endsWith("/") ? apiUrl.pathname : `${apiUrl.pathname}/`;
  const normalizedPath = String(websocketPath || "").replace(/^\/+/, "");
  const websocketUrl = new URL(normalizedPath, `${apiUrl.origin}${basePath}`);
  websocketUrl.protocol = apiUrl.protocol === "https:" ? "wss:" : "ws:";
  websocketUrl.searchParams.set("token", token);
  return websocketUrl.toString();
}

export async function fetchClusters() {
  return jsonFetch(`${API_BASE}/clusters`);
}

export async function updateListing(id, body) {
  return jsonFetch(`${API_BASE}/listings/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function unpublishAndArchiveListings(listingIds, marketplaces = null) {
  return jsonFetch(`${API_BASE}/listings/unpublish-and-archive`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ listing_ids: listingIds, marketplaces }),
    timeoutMs: 30000,
  });
}

export async function updateMarketplaceDescription(id, marketplace, description) {
  return jsonFetch(`${API_BASE}/listings/${encodeURIComponent(id)}/marketplace-descriptions/${encodeURIComponent(marketplace)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ description, provenance: "operator_edited" }),
  });
}

export async function savePublishListingChanges(id, body) {
  return jsonFetch(`${API_BASE}/listings/${id}/save-publish-changes`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    timeoutMs: 30000,
  });
}

export async function uploadListingPhotos(listingId, { files = [], role, note, source = "actual_upload", operatorState = "suggested", sellerPhotographed = false } = {}) {
  const form = new FormData();
  (files || []).forEach((file) => form.append("photos", file));
  if (role) form.append("role", role);
  if (note) form.append("note", note);
  if (source) form.append("source", source);
  if (operatorState) form.append("operator_state", operatorState);
  form.append("seller_photographed", sellerPhotographed ? "true" : "false");
  return jsonFetch(`${API_BASE}/listings/${listingId}/photos/upload`, {
    method: "POST",
    body: form,
    timeoutMs: 180000,
  });
}

export async function approveListingPhotos(listingId, storagePaths = []) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/photos/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ storage_paths: storagePaths }),
  });
}

export async function rejectListingPhotos(listingId, storagePaths = []) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/photos/reject`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ storage_paths: storagePaths }),
  });
}

export async function setPrimaryListingPhoto(listingId, storagePath) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/photos/set-primary`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ storage_path: storagePath }),
  });
}

export async function approveListing(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/approve`, {
    method: "POST",
  });
}

export async function approveListingsBulk(listingIds = []) {
  return jsonFetch(`${API_BASE}/listings/approve-bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ listing_ids: listingIds }),
  });
}

export async function deleteListing(id) {
  return jsonFetch(`${API_BASE}/listings/${id}`, {
    method: "DELETE",
  });
}

export async function deleteListingsBulk(listingIds = []) {
  return jsonFetch(`${API_BASE}/listings/delete-bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ listing_ids: listingIds }),
  });
}

export async function fetchListingTemplates(userId, categoryId) {
  const url = resolveApiUrl(`${API_BASE}/listing-templates`);
  if (userId) url.searchParams.set("user_id", String(userId));
  if (categoryId) url.searchParams.set("category_id", categoryId);
  return jsonFetch(url.toString());
}

export async function createListingTemplate(body) {
  return jsonFetch(`${API_BASE}/listing-templates`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function applyListingTemplate(listingId, templateId) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/apply-template`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ template_id: templateId }),
  });
}

export async function generateListing(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
}

export async function requestListingRevision(id, fields = [], note = "", priority = 0) {
  return jsonFetch(`${API_BASE}/listings/${id}/request-revision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fields, note, priority }),
  });
}

export async function approveAndQueueListings(listingIds, marketplaces = ['ebay']) {
  return jsonFetch(`${API_BASE}/listings/approve-and-queue`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ listing_ids: listingIds, marketplaces, confirm_live_publish: marketplaces.includes('ebay'), confirmation_phrase: 'QUEUE LIVE EBAY READY LISTINGS' }),
  });
}

export async function publishListing(id, marketplaces, extra = {}) {
  return jsonFetch(`${API_BASE}/listings/${id}/publish`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ marketplaces, ...extra }),
  });
}

export async function publishListingEbay(id, extra = {}) {
  return jsonFetch(`${API_BASE}/listings/${id}/publish/ebay`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(extra),
  });
}

export async function publishListingsBulk(listingIds = [], marketplaces, extra = {}) {
  return jsonFetch(`${API_BASE}/listings/publish-bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ listing_ids: listingIds, marketplaces, ...extra }),
  });
}

export async function fetchMarketplacePreflight(listingId, marketplace) {
  return jsonFetch(`${API_BASE}/marketplaces/${encodeURIComponent(marketplace)}/listings/${encodeURIComponent(listingId)}/preflight`);
}

export async function refreshListingReadiness(listingId, marketplace = 'ebay') {
  return jsonFetch(`${API_BASE}/listings/${encodeURIComponent(listingId)}/refresh-readiness?marketplace=${encodeURIComponent(marketplace)}`, { method: 'POST' });
}

export async function fetchMarketplacePayloadPreview(listingId, marketplace) {
  return jsonFetch(`${API_BASE}/marketplaces/${encodeURIComponent(marketplace)}/listings/${encodeURIComponent(listingId)}/payload-preview`);
}

export async function fetchMarketplacePreflightBulk(body) {
  return jsonFetch(`${API_BASE}/marketplaces/preflight/bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function exportMarketplacePreflightCsv(body) {
  const response = await fetch(`${API_BASE}/marketplaces/preflight/bulk/export`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `Request failed (${response.status} ${response.statusText})`);
  }
  return response.text();
}

export async function publishMarketplaceReadyBulk(body) {
  return jsonFetch(`${API_BASE}/marketplaces/publish-ready/bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchLaunchCandidates(params = {}) {
  const url = resolveApiUrl(`${API_BASE}/marketplaces/launch-candidates`);
  if (params.marketplace) url.searchParams.set("marketplace", params.marketplace);
  if (Number.isFinite(Number(params.max_items))) url.searchParams.set("max_items", String(Number(params.max_items)));
  if (Number.isFinite(Number(params.max_price))) url.searchParams.set("max_price", String(Number(params.max_price)));
  if (params.include_warning_only != null) url.searchParams.set("include_warning_only", String(Boolean(params.include_warning_only)));
  if (params.include_local_pickup != null) url.searchParams.set("include_local_pickup", String(Boolean(params.include_local_pickup)));
  if (params.include_risky_shipping != null) url.searchParams.set("include_risky_shipping", String(Boolean(params.include_risky_shipping)));
  return jsonFetch(url.toString());
}

export async function fetchEbayLaunchRepairQueue(params = {}) {
  const url = resolveApiUrl(`${API_BASE}/marketplaces/ebay/launch-repair-queue`);
  if (Number.isFinite(Number(params.max_items))) url.searchParams.set("max_items", String(Number(params.max_items)));
  if (Number.isFinite(Number(params.max_price))) url.searchParams.set("max_price", String(Number(params.max_price)));
  if (params.image_status) url.searchParams.set("image_status", params.image_status);
  if (params.has_category_suggestion != null) url.searchParams.set("has_category_suggestion", String(Boolean(params.has_category_suggestion)));
  if (params.repair_difficulty) url.searchParams.set("repair_difficulty", params.repair_difficulty);
  return jsonFetch(url.toString());
}

export async function applyEbayLaunchRepair(listingId, body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/listings/${encodeURIComponent(listingId)}/repair`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function runLaunchDrillDryRun(body) {
  return jsonFetch(`${API_BASE}/marketplaces/launch-drill/dry-run`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchEbayAccountReadiness() {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/account-readiness`);
}

export async function fetchEbayPolicies(marketplaceId = 'EBAY_US') {
  const url = resolveApiUrl(`${API_BASE}/marketplaces/ebay/policies`);
  if (marketplaceId) url.searchParams.set('marketplace_id', marketplaceId);
  return jsonFetch(url.toString());
}

export async function syncEbayPolicySettings(body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/policies/sync`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export async function selectEbayPolicySettings(body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/policies/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function verifyEbayMerchantLocation(body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/location/verify`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function createEbayMerchantLocation(body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/location/create`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function refreshEbayPolicySettings() {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/policies/refresh`, {
    method: "POST",
  });
}

export async function fetchMarketplaceStatus(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/marketplace_status`);
}

export async function syncSoldEverywhere(listingIds = []) {
  return jsonFetch(`${API_BASE}/listings/sync_sold`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ listing_ids: listingIds }),
  });
}

export async function fetchMarketplaces() {
  return jsonFetch(`${API_BASE}/marketplaces`);
}

export async function connectMarketplace(name, userId) {
  const url = resolveApiUrl(`${API_BASE}/marketplaces/${name}/connect`);
  if (userId) url.searchParams.set("user_id", String(userId));
  return jsonFetch(url.toString(), { method: "POST" });
}

export async function fetchEbayAuthUrl(userId, redirectUri) {
  const url = resolveApiUrl(`${API_BASE}/ebay/auth/url`);
  url.searchParams.set("user_id", userId);
  if (redirectUri) url.searchParams.set("redirect_uri", redirectUri);
  return jsonFetch(url.toString());
}

export async function importEbayTokens(body, userId) {
  const url = resolveApiUrl(`${API_BASE}/ebay/account/manual`);
  if (userId) url.searchParams.set("user_id", String(userId));
  return jsonFetch(url.toString(), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchPublicSitePage(slug) {
  return jsonFetch(`${API_BASE}/auth/public/site-pages/${encodeURIComponent(slug)}`);
}

export async function fetchEbayStatus(id) {
  return jsonFetch(`${API_BASE}/ebay/status/${id}`);
}

export async function fetchAnalyticsOverview(userId) {
  const url = resolveApiUrl(`${API_BASE}/analytics/overview`);
  if (userId) url.searchParams.set("user_id", String(userId));
  return jsonFetch(url.toString());
}

export async function fetchAnalyticsDashboard(userId, days = 30) {
  const url = resolveApiUrl(`${API_BASE}/analytics/dashboard`);
  if (userId) url.searchParams.set("user_id", String(userId));
  url.searchParams.set("days", String(days));
  return jsonFetch(url.toString());
}

export async function fetchPricingRecommendation(id) {
  return jsonFetch(`${API_BASE}/pricing/recommendations/${id}`);
}

export async function refreshPricingRecommendation(id) {
  return jsonFetch(`${API_BASE}/pricing/recommendations/${id}/refresh`, {
    method: "POST",
  });
}

export function refreshVineListingPrice(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/pricing/refresh`, { method: 'POST' });
}

export async function createPricingResearchSession(id) {
  return jsonFetch(`${API_BASE}/pricing/research-sessions/${id}`, { method: "POST" });
}

export async function fetchPricingResearchSession(id) {
  return jsonFetch(`${API_BASE}/pricing/research-sessions/${id}`);
}

export async function fetchLatestPricingResearchForListing(listingId) {
  return jsonFetch(`${API_BASE}/pricing/research-sessions/listing/${listingId}/latest`);
}

export async function capturePricingResearch(sessionId, body) {
  return jsonFetch(`${API_BASE}/pricing/research-sessions/${sessionId}/capture`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function capturePricingResearchClipboard(sessionId, body) {
  return jsonFetch(`${API_BASE}/pricing/research-sessions/${sessionId}/capture-clipboard`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

export async function decidePricingResearchSession(sessionId, action = "KEEP_CURRENT_PRICE") {
  return jsonFetch(`${API_BASE}/pricing/research-sessions/${sessionId}/decision`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action }),
  });
}

export async function researchListingFitment(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/fitment/research`, { method: "POST" });
}

export async function applyPricingRecommendation(id, body) {
  return jsonFetch(`${API_BASE}/pricing/recommendations/${id}/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function decideUnderpricing(id, action) {
  return jsonFetch(`${API_BASE}/pricing/recommendations/${id}/decision`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  });
}

export async function bulkPricingAction(body) {
  return jsonFetch(`${API_BASE}/pricing/recommendations/bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchListingReadiness(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/readiness`);
}

export async function optimizeListing(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/optimize`, { method: "POST" });
}

export async function fetchPrediction(id) {
  return jsonFetch(`${API_BASE}/predictions/${id}`);
}

export async function fetchAlerts(userId) {
  const url = resolveApiUrl(`${API_BASE}/alerts`);
  if (userId) url.searchParams.set("user_id", String(userId));
  return jsonFetch(url.toString());
}

export async function fetchListingPricing(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/pricing`);
}

export async function fetchListingIntelligence(id) {
  return jsonFetch(`${API_BASE}/listings/${id}/intelligence`);
}

export async function resolveListingCategory(id, marketplace = "ebay") {
  return jsonFetch(`${API_BASE}/listings/${encodeURIComponent(id)}/resolve-category?marketplace=${encodeURIComponent(marketplace)}`, { method: "POST" });
}

export async function fetchAutonomousConfig() {
  return jsonFetch(`${API_BASE}/config/autonomous`);
}

export async function toggleAutonomousMode(enabled) {
  return jsonFetch(`${API_BASE}/config/toggle-autonomous`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(typeof enabled === "boolean" ? { enabled } : {}),
  });
}

export async function runDashboardOperatorCommand(body = {}, { timeoutMs = 180000 } = {}) {
  return jsonFetch(`${API_BASE}/dashboard/operator-command`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    timeoutMs,
  });
}

export async function fetchOperatorTools() {
  return jsonFetch(`${API_BASE}/dashboard/operator-tools`);
}

export async function fetchAIUsageBudget() {
  return jsonFetch(`${API_BASE}/ai/usage-budget`);
}

export async function fetchEbayOfferDashboard(userId) {
  const url = resolveApiUrl(`${API_BASE}/ebay/offers/dashboard`);
  if (userId) url.searchParams.set("user_id", String(userId));
  return jsonFetch(url.toString());
}

export async function fetchPlatformConfig(userId) {
  return jsonFetch(`${API_BASE}/users/${userId}/platform-config`);
}

export async function fetchAccountSetupSummary(userId) {
  return jsonFetch(`${API_BASE}/users/${userId}/setup`);
}

export async function updatePlatformConfig(userId, marketplaces) {
  return jsonFetch(`${API_BASE}/users/${userId}/platform-config`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ marketplaces }),
  });
}

export async function updateMarketplaceConnection(userId, marketplace, body) {
  return jsonFetch(`${API_BASE}/users/${userId}/marketplace-connections/${marketplace}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function confirmMercariEmptyCatalog(userId, sellerHandle) {
  return jsonFetch(`${API_BASE}/users/${userId}/marketplace-connections/mercari/confirm-empty-catalog`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ seller_handle: sellerHandle, confirm_empty: true }),
  });
}

export async function confirmFacebookRemoteAbsence(listingId, body) {
  return jsonFetch(`${API_BASE}/listings/${listingId}/facebook/confirm-remote-absence`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchStorageUnitBatches() {
  return jsonFetch(`${API_BASE}/batch/storage-unit`);
}

export async function ingestPhotos({ files, storageUnitName }) {
  const form = new FormData();
  (files || []).forEach((file) => form.append("photos", file));
  if (storageUnitName) form.append("storage_unit_name", storageUnitName);
  return jsonFetch(`${API_BASE}/ingest/photos`, {
    method: "POST",
    body: form,
    timeoutMs: 180000,
  });
}

export async function createStorageUnitBatch({
  zipFile,
  imageUrls,
  storageUnitName,
  overnightMode = false,
}) {
  const form = new FormData();
  if (zipFile) form.append("zip_file", zipFile);
  if (imageUrls?.length) form.append("image_urls", JSON.stringify(imageUrls));
  if (storageUnitName) form.append("storage_unit_name", storageUnitName);
  form.append("overnight_mode", String(overnightMode));
  return jsonFetch(`${API_BASE}/batch/storage-unit`, {
    method: "POST",
    body: form,
    timeoutMs: 300000,
  });
}

export async function fetchStorageUnitBatch(batchId) {
  return jsonFetch(`${API_BASE}/batch/storage-unit/${batchId}`);
}

export async function runOvernightBatch(batchId) {
  return jsonFetch(`${API_BASE}/batch/storage-unit/${batchId}/run-overnight`, {
    method: "POST",
  });
}

export async function runAllOvernightBatches() {
  return jsonFetch(`${API_BASE}/batch/storage-unit/run-overnight`, {
    method: "POST",
  });
}

export async function fetchInventory(filters = {}) {
  const url = resolveApiUrl(`${API_BASE}/inventory`);
  if (filters.label) url.searchParams.set("label", filters.label);
  if (filters.quantityGtOne) url.searchParams.set("quantity_gt_one", "true");
  if (filters.stale) url.searchParams.set("stale", "true");
  if (filters.search) url.searchParams.set("search", filters.search);
  if (filters.page) url.searchParams.set("page", String(filters.page));
  if (filters.pageSize)
    url.searchParams.set("page_size", String(filters.pageSize));
  return jsonFetch(url.toString());
}

export async function fetchInventorySummary() {
  return jsonFetch(`${API_BASE}/inventory/summary`);
}

export async function uploadVineReport(file) {
  const form = new FormData();
  form.append("file", file);
  return jsonFetch(`${API_BASE}/imports/vine/upload`, {
    method: "POST",
    body: form,
    timeoutMs: 300000,
  });
}

export async function fetchVineBatches() {
  return jsonFetch(`${API_BASE}/imports/vine/batches`);
}

export async function fetchVinePricingRecovery() {
  return jsonFetch(`${API_BASE}/imports/vine/pricing-recovery`);
}

export async function runVinePricingRecovery() {
  return jsonFetch(`${API_BASE}/imports/vine/pricing-recovery/run`, { method: "POST" });
}

export async function fetchVineBatch(batchId) {
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}`);
}

export async function fetchVineMedia(batchId, itemIds) {
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}/fetch-media`, {
    method: "POST",
    timeoutMs: 0,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ item_ids: itemIds }),
  });
}

export async function repairVineImages(batchId, itemIds) {
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}/repair-images`, {
    method: "POST",
    timeoutMs: 0,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ item_ids: itemIds }),
  });
}

export async function enqueueVineImageRecovery(listingIds) {
  return jsonFetch(`${API_BASE}/listings/vine/image-recovery/enqueue`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ listing_ids: listingIds }),
  });
}

export async function fetchVineImageRecoveryJobs() {
  return jsonFetch(`${API_BASE}/imports/vine/image-recovery-jobs`);
}

export async function attachVineImageRecoveryCandidate(jobId, candidateIndex) {
  return jsonFetch(`${API_BASE}/imports/vine/image-recovery-jobs/${jobId}/candidates/${candidateIndex}/attach`, { method: 'POST' });
}

export async function rejectVineImageRecoveryCandidate(jobId, candidateIndex) {
  return jsonFetch(`${API_BASE}/imports/vine/image-recovery-jobs/${jobId}/candidates/${candidateIndex}/reject`, { method: 'POST' });
}

export async function retryVineImageRecoveryJob(jobId) {
  return jsonFetch(`${API_BASE}/imports/vine/image-recovery-jobs/${jobId}/retry`, { method: 'POST' });
}

export async function refreshVineDraftMetadata(batchId) {
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}/refresh-drafts`, {
    method: "POST",
    timeoutMs: 0,
  });
}

export async function createVineInventory(batchId, itemIds, includeLocked = true, includeCancelled = false) {
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}/create-inventory`, {
    method: "POST",
    timeoutMs: 0,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ item_ids: itemIds, include_locked: includeLocked, include_cancelled: includeCancelled }),
  });
}

export async function createVineDrafts(batchId, itemIds, options = {}) {
  const {
    fetchMediaFirst = false,
    requireMediaForAsin = false,
    allowDraftsWithoutMedia = false,
    includeCancelled = false,
  } = options || {};
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}/create-drafts`, {
    method: "POST",
    timeoutMs: 0,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      item_ids: itemIds,
      fetch_media_first: !!fetchMediaFirst,
      require_media_for_asin: !!requireMediaForAsin,
      allow_drafts_without_media: !!allowDraftsWithoutMedia,
      include_cancelled: !!includeCancelled,
    }),
  });
}

export async function autoBuildVineDrafts(batchId, options = {}) {
  const {
    itemIds = [],
    newOnly = true,
    includeCancelled = true,
  } = options || {};
  return jsonFetch(`${API_BASE}/imports/vine/batches/${batchId}/auto-build`, {
    method: "POST",
    timeoutMs: 0,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      item_ids: itemIds,
      new_only: !!newOnly,
      include_cancelled: !!includeCancelled,
    }),
  });
}

export async function updateVineItem(itemId, body) {
  return jsonFetch(`${API_BASE}/imports/vine/items/${itemId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function retryVineItemDiscovery(itemId) {
  return jsonFetch(`${API_BASE}/imports/vine/items/${itemId}/retry-discovery`, {
    method: "POST",
  });
}

export async function bulkEditInventory(payload) {
  return jsonFetch(`${API_BASE}/inventory/bulk-edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function runInventoryBulkJob(payload) {
  return jsonFetch(`${API_BASE}/inventory/bulk`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function fetchBulkJob(jobId) {
  return jsonFetch(`${API_BASE}/bulk-jobs/${jobId}`);
}

export async function fetchSalesDashboard(userId, limit = 100, options = {}) {
  const url = resolveApiUrl(`${API_BASE}/sales/dashboard`);
  if (userId) url.searchParams.set("user_id", String(userId));
  url.searchParams.set("limit", String(limit));
  if (options.search) url.searchParams.set("search", options.search);
  if (options.marketplace) url.searchParams.set("marketplace", options.marketplace);
  if (options.sortBy) url.searchParams.set("sort_by", options.sortBy);
  if (options.sortDir) url.searchParams.set("sort_dir", options.sortDir);
  return jsonFetch(url.toString());
}

export async function fetchSalesOperationsSummary() {
  return jsonFetch(`${API_BASE}/sales/operations-summary`);
}

export function downloadSalesReportCsv(userId) {
  const suffix = userId ? `?user_id=${userId}` : '';
  window.open(`${API_BASE}/sales/reports/sales.csv${suffix}`, '_blank', 'noopener,noreferrer');
}

export function downloadInventoryReportCsv(userId) {
  const suffix = userId ? `?user_id=${userId}` : '';
  window.open(`${API_BASE}/sales/reports/inventory.csv${suffix}`, '_blank', 'noopener,noreferrer');
}

export async function updateSaleDetails(saleId, body) {
  return jsonFetch(`${API_BASE}/sales/${saleId}/details`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function syncEbayListing(listingId, body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/listings/${listingId}/sync`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function refreshEbayInventory(body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/sync`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function previewEbayShippingHandlingOperations(userId) {
  const url = resolveApiUrl(`${API_BASE}/ebay/operations/shipping-handling-preview`);
  if (userId) url.searchParams.set('user_id', String(userId));
  return jsonFetch(url.toString(), { method: 'POST', timeoutMs: 180000 });
}

export async function previewFailedEbayBatchRecovery(batchId) {
  return jsonFetch(`${API_BASE}/failed-batches/${encodeURIComponent(batchId)}/recovery-preview`, { timeoutMs: 60000 });
}

export async function searchFailedEbayBatchCategoryCandidates(batchId, listingId, query) {
  const url = new URL(`${API_BASE}/failed-batches/${encodeURIComponent(batchId)}/listings/${encodeURIComponent(listingId)}/category-candidates`, window.location.origin);
  url.searchParams.set('q', String(query || '').trim());
  return jsonFetch(url.toString(), { timeoutMs: 60000 });
}

export async function refreshEbayHistory(body = {}) {
  return jsonFetch(`${API_BASE}/marketplaces/ebay/sync/history`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function reconcileSale(saleId, body = {}) {
  return jsonFetch(`${API_BASE}/sales/${saleId}/reconcile`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function recordManualSale(body) {
  return jsonFetch(`${API_BASE}/sales/manual`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchSaleDetectionSettings(userId) {
  return jsonFetch(`${API_BASE}/sales/settings/${userId}`);
}

export async function updateSaleDetectionSettings(userId, marketplaces) {
  return jsonFetch(`${API_BASE}/sales/settings/${userId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ marketplaces }),
  });
}

export async function fetchOfferRules(userId) {
  return jsonFetch(`${API_BASE}/sales/offers/rules/${userId}`);
}

export async function updateOfferRules(userId, body) {
  return jsonFetch(`${API_BASE}/sales/offers/rules/${userId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function sendOffersNow(userId) {
  return jsonFetch(`${API_BASE}/sales/offers/send/${userId}`, { method: "POST" });
}

export async function fetchOfferHistory(userId) {
  const url = resolveApiUrl(`${API_BASE}/sales/offers/history`);
  if (userId) url.searchParams.set("user_id", String(userId));
  return jsonFetch(url.toString());
}

export async function fetchGooglePhotosWatch() {
  return fetchIntakeSettings().then((payload) => ({
    enabled: Boolean(payload?.enabled),
    auto_enrich: Boolean(payload?.auto_draft_listing ?? true),
    album_url: payload?.album_url || "",
    last_synced_at: payload?.last_synced_at || null,
    last_imported_count: Number(payload?.last_imported_count || 0),
    last_error: payload?.last_error || null,
  }));
}

export async function updateGooglePhotosWatch(body) {
  return updateIntakeSettings({
    enabled: Boolean(body?.enabled),
    album_url: body?.album_url || "",
    auto_draft_listing: Boolean(body?.auto_enrich ?? true),
  }).then((payload) => ({
    enabled: Boolean(payload?.enabled),
    auto_enrich: Boolean(payload?.auto_draft_listing ?? true),
    album_url: payload?.album_url || "",
    last_synced_at: payload?.last_synced_at || null,
    last_imported_count: Number(payload?.last_imported_count || 0),
    last_error: payload?.last_error || null,
  }));
}

export async function runGooglePhotosWatch() {
  return jsonFetch(`${API_BASE}/import/google-photos/watch/run`, {
    method: "POST",
  });
}

export function toPublicImageUrl(path) {
  if (!path) return "";
  if (
    path.startsWith("http://") ||
    path.startsWith("https://") ||
    path.startsWith("blob:") ||
    path.startsWith("/media/")
  )
    return path;
  const marker = "/storage/";
  const mediaBase = API_BASE === "/api" ? "/media" : `${API_BASE}/media`;
  const idx = path.indexOf(marker);
  if (idx >= 0) {
    return `${mediaBase}/${path.slice(idx + marker.length)}`;
  }
  if (path.startsWith("storage/")) {
    return `${mediaBase}/${path.slice("storage/".length)}`;
  }
  if (path.startsWith("./storage/")) {
    return `${mediaBase}/${path.replace("./storage/", "")}`;
  }
  return path;
}

export function toThumbnailImageUrl(path, width = 200, height = 200) {
  const publicPath = toPublicImageUrl(path);
  // Normalize both relative and absolute URLs emitted by older listing rows.
  // A number of imported/recovery records predate the public-media helper and
  // contain either an absolute host URL or `/api/media/...`; both are still
  // local originals and must use a bounded derivative in catalog views.
  const localMatch = String(publicPath || '').match(/^(?:https?:\/\/[^/]+)?\/(?:api\/)?media\/([^?#]+)/i);
  if (!localMatch) return publicPath;
  const mediaPath = `/media/${localMatch[1]}`;
  // The derivative endpoint intentionally caps each dimension at 512px.
  // Keep every caller (including old pages asking for 600px) within that
  // contract so public product cards do not receive a 422 response.
  const boundedDimension = (value) => Math.min(512, Math.max(48, Math.round(Number(value) || 200)));
  return `/media/thumbnail?path=${encodeURIComponent(mediaPath)}&width=${boundedDimension(width)}&height=${boundedDimension(height)}`;
}

export async function processListingPhoto({
  listingId,
  sourceImage,
  edits,
  removeBackground = false,
  file,
}) {
  const form = new FormData();
  form.append("edits", JSON.stringify(edits || {}));
  form.append("remove_background", String(removeBackground));
  if (sourceImage) form.append("source_image", sourceImage);
  if (file) form.append("photo", file);
  return jsonFetch(`${API_BASE}/listings/${listingId}/photo-tools`, {
    method: "POST",
    body: form,
  });
}

export async function diagnoseListings(listingIds, { runFreshPreflight = true, marketplace = "ebay" } = {}) {
  return jsonFetch(`${API_BASE}/admin/listing-diagnostics`, {
    method: "POST",
    body: JSON.stringify({ listing_ids: listingIds, marketplace, run_fresh_preflight: runFreshPreflight }),
  });
}

export function fetchOnboardingState() {
  return jsonFetch(`${API_BASE}/onboarding/state`);
}

export function startOnboarding() {
  return jsonFetch(`${API_BASE}/onboarding/start`, { method: 'POST' });
}

export function skipOnboardingForNow() {
  return jsonFetch(`${API_BASE}/onboarding/skip-for-now`, { method: 'POST' });
}

export function restartOnboarding() {
  return jsonFetch(`${API_BASE}/onboarding/restart`, { method: 'POST' });
}

export function saveOnboardingSelection(marketplaces) {
  return jsonFetch(`${API_BASE}/onboarding/selection`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ marketplaces }),
  });
}

export function saveOnboardingStep(stepId) {
  return jsonFetch(`${API_BASE}/onboarding/step`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ step_id: stepId }),
  });
}

export function confirmFacebookOnboardingLocation(location) {
  return jsonFetch(`${API_BASE}/onboarding/facebook-location`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ location }),
  });
}

export function skipOnboardingTask(taskId) {
  return jsonFetch(`${API_BASE}/onboarding/skip/${encodeURIComponent(taskId)}`, { method: 'POST' });
}

export function chooseOnboardingAiMode(mode) {
  return jsonFetch(`${API_BASE}/onboarding/ai/mode`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode }),
  });
}

export function testOnboardingOpenAiKey(apiKey) {
  return jsonFetch(`${API_BASE}/onboarding/ai/test`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key: apiKey }),
    timeoutMs: 30000,
  });
}

export function verifyOnboardingTask(taskId) {
  return jsonFetch(`${API_BASE}/onboarding/verify/${encodeURIComponent(taskId)}`, { method: 'POST' });
}

export function askOnboardingHelp(taskId, question) {
  return jsonFetch(`${API_BASE}/onboarding/help`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: taskId, question }),
    timeoutMs: 25000,
  });
}

export function startMarketplaceDiagnostic(marketplace, categoryPath = null) {
  return jsonFetch(`${API_BASE}/browser-extension/diagnostics/${encodeURIComponent(marketplace)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(categoryPath?.length ? { category_path: categoryPath } : {}), timeoutMs: 15000,
  });
}

export function fetchMarketplaceDiagnostic(jobId) {
  return jsonFetch(`${API_BASE}/browser-extension/diagnostics/${encodeURIComponent(jobId)}`);
}

export function fetchLatestMarketplaceDiagnostic(marketplace) {
  return jsonFetch(`${API_BASE}/browser-extension/diagnostics/latest/${encodeURIComponent(marketplace)}`);
}

export function fetchMarketplaceDiagnosticHistory(marketplace, limit = 5) {
  return jsonFetch(`${API_BASE}/browser-extension/diagnostics/history/${encodeURIComponent(marketplace)}?limit=${encodeURIComponent(limit)}`);
}

export function startMercariInventoryDryRun(listingId, deviceId = null, overrides = {}) {
  const normalizedOverrides = { ...(overrides || {}) };
  if (Object.hasOwn(normalizedOverrides, 'package_weight')) {
    const rawWeight = typeof normalizedOverrides.package_weight === 'string'
      ? normalizedOverrides.package_weight.trim()
      : normalizedOverrides.package_weight;
    if (rawWeight == null || rawWeight === '') {
      delete normalizedOverrides.package_weight;
    } else {
      const weight = Number(rawWeight);
      if (!Number.isFinite(weight) || weight <= 0 || weight > 2400) {
        throw new Error('Enter a packed weight greater than zero and no more than 2400, or leave it blank for operator review.');
      }
      normalizedOverrides.package_weight = weight;
    }
  }
  if (normalizedOverrides.package_weight_unit != null
      && !['oz', 'lb', 'g', 'kg'].includes(normalizedOverrides.package_weight_unit)) {
    throw new Error('Choose a valid packed weight unit: oz, lb, g, or kg.');
  }
  return jsonFetch(`${API_BASE}/listings/${encodeURIComponent(listingId)}/mercari-inventory-dry-run`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...(deviceId ? { device_id: deviceId } : {}), ...normalizedOverrides }), timeoutMs: 20000,
  });
}

export function fetchLatestMercariInventoryDryRun(listingId) {
  return jsonFetch(`${API_BASE}/listings/${encodeURIComponent(listingId)}/mercari-inventory-dry-run/latest`);
}

export function fetchMercariInventoryDryRun(jobId) {
  return jsonFetch(`${API_BASE}/browser-extension/diagnostics/${encodeURIComponent(jobId)}`);
}

export function recordOnboardingEvent(eventName, taskId = null) {
  return jsonFetch(`${API_BASE}/onboarding/event`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ event: eventName, task_id: taskId }),
  });
}

// Return a safe diff for a field- and marketplace-scoped edit. The server
// validates ownership and never mutates the listing during this request.
export function previewMarketplaceOperation(listingId, operation) {
  return jsonFetch(`${API_BASE}/listings/${encodeURIComponent(listingId)}/marketplace-operation/preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(operation || {}),
  });
}

export function fetchScannerCommands() {
  return jsonFetch(`${API_BASE}/inventory/scanner/commands`);
}

export function dispatchScannerScan(value, { sessionId, operationId, workstationState } = {}) {
  return jsonFetch(`${API_BASE}/inventory/scanner/dispatch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value, session_id: sessionId, operation_id: operationId, workstation_state: workstationState }),
  });
}

export function fetchScannerSession(sessionId) {
  return jsonFetch(`${API_BASE}/inventory/scanner/sessions/${encodeURIComponent(sessionId)}`);
}
