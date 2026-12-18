import Link from 'next/link';
import { useRouter } from 'next/router';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import toast from 'react-hot-toast';

import AppShell from '../../components/layout/AppShell';
import { PageAside, PageBand, PageFrame, PageMain, PageSplit } from '../../components/layout/PageFrame';
import ActionBar from '../../components/ui/action-bar';
import Button from '../../components/ui/button';
import CollapsiblePanel from '../../components/ui/collapsible-panel';
import DataTable from '../../components/ui/data-table';
import EmptyState from '../../components/ui/empty-state';
import ErrorState from '../../components/ui/error-state';
import LoadingSkeleton from '../../components/ui/loading-skeleton';
import PageHeader from '../../components/ui/page-header';
import StatusPill from '../../components/ui/status-pill';
import VineImportHistoryTable from '../../components/vine/VineImportHistoryTable';
import { useAuth } from '../../contexts/AuthContext';
import useDashboardData from '../../hooks/useDashboardData';
import { vineRecoveryCandidateIdentity } from '../../lib/vineImageRecoveryPresentation';
import {
  autoBuildVineDrafts,
  createVineDrafts,
  createVineInventory,
  fetchVineBatch,
  fetchVineBatches,
  fetchVineMedia,
  applyEbayLaunchRepair,
  repairVineImages,
  refreshVineDraftMetadata,
  toggleAutonomousMode,
  updateCurrentUser,
  updateVineItem,
  uploadVineReport,
  retryVineItemDiscovery,
  fetchVineImageRecoveryJobs,
  attachVineImageRecoveryCandidate,
  rejectVineImageRecoveryCandidate,
  retryVineImageRecoveryJob,
  fetchVinePricingRecovery,
  runVinePricingRecovery,
  toThumbnailImageUrl,
} from '../../lib/api';

function formatDate(value) {
  if (!value) return '—';
  return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric' }).format(new Date(value));
}

function buildSkippedCsv(items) {
  const rows = [
    ['id', 'product_name', 'asin', 'order_number', 'eligibility_status', 'warnings', 'restricted_reasons'],
    ...items
      .filter((item) => item.eligibility_status !== 'eligible' || item.restricted_review_required || (item.parse_warnings_json || []).length)
      .map((item) => [
        item.id,
        item.product_name || '',
        item.asin || '',
        item.order_number || '',
        item.eligibility_status,
        (item.parse_warnings_json || []).join('; '),
        (item.restricted_reasons || []).join('; '),
      ]),
  ];
  return rows.map((row) => row.map((value) => `"${String(value).replaceAll('"', '""')}"`).join(',')).join('\n');
}

function isDuplicateVineRow(item) {
  return (item.parse_warnings_json || []).some((warning) => String(warning).toLowerCase().startsWith('duplicate of prior vine import row'));
}

// Older Vine batches recorded the created Listing FK in inventory_item_id
// before listing_id became the canonical field.  Both fields point to the
// same durable Listing; treating only listing_id as proof of creation made
// already-created inventory appear as "Not created" in this table.
function linkedListingId(item) {
  return item?.listing_id || item?.inventory_item_id || null;
}

function getVineImageStatus(item) {
  if (isDuplicateVineRow(item)) return 'duplicate';
  if (item.media_status === 'cached' || item.media_status === 'fetched') return 'images';
  if (!item.media_status || item.media_status === 'pending') return 'needs_images';
  return String(item.media_status || 'pending');
}

export default function VineImportPage() {
  const router = useRouter();
  const { user, refreshUser } = useAuth();
  const { autonomousConfig, reload } = useDashboardData(user?.id);
  const fileInputRef = useRef(null);
  const [uploading, setUploading] = useState(false);
  const [busyAction, setBusyAction] = useState('');
  const [batches, setBatches] = useState([]);
  const [activeBatch, setActiveBatch] = useState(null);
  const [selectedIds, setSelectedIds] = useState([]);
  const [lastDraftListingIds, setLastDraftListingIds] = useState([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [loadingBatchId, setLoadingBatchId] = useState(null);
  const [batchDetailError, setBatchDetailError] = useState('');
  const [failedBatchId, setFailedBatchId] = useState(null);
  const [enforceSixMonthLock, setEnforceSixMonthLock] = useState(true);
  const [draftProgress, setDraftProgress] = useState(null);
  const [workflowStage, setWorkflowStage] = useState('');
  const [filterMode, setFilterMode] = useState('all');
  const [imageRecoveryJobs, setImageRecoveryJobs] = useState([]);
  const [recoveryQueueFilter, setRecoveryQueueFilter] = useState('priority');
  const [recoverySearch, setRecoverySearch] = useState('');
  const [selectedRecoveryCandidates, setSelectedRecoveryCandidates] = useState([]);
  const [recoverySelectionHydratedKey, setRecoverySelectionHydratedKey] = useState(null);
  const [bulkRecoveryBusy, setBulkRecoveryBusy] = useState(false);
  const [vinePricingStatus, setVinePricingStatus] = useState(null);
  const [vinePricingBusy, setVinePricingBusy] = useState(false);

  const recoverySelectionStorageKey = user?.id ? `posterpro-vine-recovery-selection:${user.id}` : null;
  useEffect(() => {
    if (!recoverySelectionStorageKey || typeof window === 'undefined') return;
    setRecoverySelectionHydratedKey(null);
    try {
      const stored = JSON.parse(window.sessionStorage.getItem(recoverySelectionStorageKey) || '[]');
      setSelectedRecoveryCandidates(Array.isArray(stored) ? stored.filter((value) => typeof value === 'string').slice(0, 20) : []);
    } catch {
      setSelectedRecoveryCandidates([]);
    }
    const timer = window.setTimeout(() => setRecoverySelectionHydratedKey(recoverySelectionStorageKey), 0);
    return () => window.clearTimeout(timer);
  }, [recoverySelectionStorageKey]);

  useEffect(() => {
    if (recoverySelectionHydratedKey !== recoverySelectionStorageKey || !recoverySelectionStorageKey || typeof window === 'undefined') return;
    window.sessionStorage.setItem(recoverySelectionStorageKey, JSON.stringify(selectedRecoveryCandidates.slice(0, 20)));
  }, [recoverySelectionHydratedKey, recoverySelectionStorageKey, selectedRecoveryCandidates]);

  const runAutoBuild = async (batchId, options = {}) => {
    setBusyAction('auto-build');
    try {
      const result = await autoBuildVineDrafts(batchId, options);
      const listingIds = Array.isArray(result?.listing_ids) ? result.listing_ids : [];
      setLastDraftListingIds(listingIds);
      setFilterMode('new');
      await loadBatches(batchId);
      const created = Number(result?.draft_result?.created || 0);
      const updated = Number(result?.draft_result?.updated || 0);
      const skipped = Number(result?.draft_result?.skipped || 0);
      const duplicates = Number(result?.duplicates_skipped || 0);
      const bridgeRefetched = Number(result?.repair_result?.bridge_refetched || 0);
      const bridgeFailed = Number(result?.repair_result?.bridge_failed || 0);
      toast.success(
        `Auto-build finished (${created} created, ${updated} updated, ${skipped} skipped, ${duplicates} duplicates ignored, ${bridgeRefetched} image repairs, ${bridgeFailed} image gaps).`,
      );
      return result;
    } catch (error) {
      toast.error(error.message || 'Auto-build failed.');
      throw error;
    } finally {
      setBusyAction('');
    }
  };

  const waitForAutoBuild = async (batchId) => {
    // Upload owns the initial build (synchronously in development, durable
    // worker in production). Poll its status instead of enqueueing a second
    // build from the browser.
    for (let attempt = 0; attempt < 180; attempt += 1) {
      const history = await fetchVineBatches();
      const batchStatus = (history || []).find((entry) => Number(entry.id) === Number(batchId));
      const status = String(batchStatus?.stats_json?.auto_build_status || '').toLowerCase();
      if (status === 'failed') {
        throw new Error(batchStatus?.stats_json?.auto_build_error || 'Vine draft generation failed.');
      }
      if (status !== 'queued' && status !== 'processing') return fetchVineBatch(batchId);
      setWorkflowStage(`Batch #${batchId} is building drafts (${status})…`);
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
    throw new Error('Vine draft generation is still running. The batch remains saved; refresh it to check progress.');
  };

  const canAccess = !!user?.can_access_vine_import && user?.profile_preferences?.vine_features_enabled !== false;

  useEffect(() => {
    setEnforceSixMonthLock(user?.vine_enforce_six_month_lock ?? true);
  }, [user?.vine_enforce_six_month_lock]);

  useEffect(() => {
    if (!canAccess) return;
    fetchVinePricingRecovery().then(setVinePricingStatus).catch(() => {});
  }, [canAccess]);

  const loadBatches = async (batchId = null) => {
    if (!canAccess) return;
    setLoading(true);
    setLoadError('');
    try {
      const history = await fetchVineBatches();
      setBatches(history || []);
      const targetId = batchId || activeBatch?.id || history?.[0]?.id;
      if (targetId) {
        const details = await fetchVineBatch(targetId);
        setActiveBatch(details);
        setSelectedIds([]);
      } else {
        setActiveBatch(null);
      }
    } catch (error) {
      setLoadError(error.message || 'Failed to load Vine import history.');
    } finally {
      setLoading(false);
    }
  };

  const loadVinePricingStatus = async () => {
    const result = await fetchVinePricingRecovery();
    setVinePricingStatus(result);
    return result;
  };

  const startVinePricingRecovery = async () => {
    setVinePricingBusy(true);
    try {
      await runVinePricingRecovery();
      toast.success('Vine pricing evidence recovery queued. It will not change asking prices or approve listings.');
      await loadVinePricingStatus();
    } catch (error) {
      toast.error(error.message || 'Could not queue Vine pricing recovery.');
    } finally {
      setVinePricingBusy(false);
    }
  };

  const openImportBatch = async (row) => {
    if (!row?.id || loadingBatchId) return;
    setLoadingBatchId(Number(row.id));
    setBatchDetailError('');
    setFailedBatchId(null);
    try {
      const details = await fetchVineBatch(row.id);
      setActiveBatch(details);
      setSelectedIds([]);
    } catch (error) {
      setFailedBatchId(Number(row.id));
      setBatchDetailError(error.message || `Could not load Vine import #${row.id}.`);
    } finally {
      setLoadingBatchId(null);
    }
  };

  useEffect(() => {
    if (!router.isReady) return;
    const requestedBatchId = Number.parseInt(String(router.query.batch || ''), 10);
    loadBatches(Number.isFinite(requestedBatchId) ? requestedBatchId : null).catch(() => undefined);
  }, [canAccess, router.isReady, router.query.batch]);

  const loadImageRecoveryJobs = useCallback(async () => {
    if (!canAccess) return;
    try { setImageRecoveryJobs(await fetchVineImageRecoveryJobs() || []); } catch { /* keep the import workflow available if recovery status is offline */ }
  }, [canAccess]);
  useEffect(() => {
    if (!canAccess) return undefined;
    loadImageRecoveryJobs();
    const timer = setInterval(loadImageRecoveryJobs, 30000);
    return () => clearInterval(timer);
  }, [canAccess, loadImageRecoveryJobs]);

  const reviewRecoveryCandidate = async (job, index, action) => {
    setBusyAction(`image-recovery-${job.id}-${index}`);
    try {
      if (action === 'attach') await attachVineImageRecoveryCandidate(job.id, index);
      else await rejectVineImageRecoveryCandidate(job.id, index);
      setSelectedRecoveryCandidates((current) => current.filter((key) => key !== `${job.id}:${index}`));
      await Promise.all([loadImageRecoveryJobs(), loadBatches(activeBatch?.id)]);
      toast.success(action === 'attach' ? 'Candidate added to the draft as a pending reference image.' : 'Candidate rejected; source media retained for audit.');
    } catch (error) { toast.error(error.message || 'Image review action failed.'); }
    finally { setBusyAction(''); }
  };

  const recoveryQueue = useMemo(() => {
    const query = recoverySearch.trim().toLowerCase();
    const rows = imageRecoveryJobs.map((job) => {
      const candidates = (job.candidates || []).map((candidate, index) => ({
        candidate,
        index,
        identity: vineRecoveryCandidateIdentity(job, candidate),
      }));
      const exactCount = candidates.filter((row) => row.identity.identityClass === 'exact_page_asin').length;
      const selectableCount = candidates.filter((row) => row.identity.canAttach && !row.candidate.attached_to_listing && row.candidate.operator_state !== 'rejected').length;
      const listingStatus = String(job.listing?.status || '').toLowerCase();
      const isActive = !!job.listing && !['archived', 'archived_sold', 'sold', 'deleted'].includes(listingStatus);
      return { job, candidates, exactCount, selectableCount, isActive };
    }).filter(({ job, candidates, exactCount, selectableCount, isActive }) => {
      const matchesSearch = !query || [job.asin, job.title_hint, job.listing?.title, job.listing_id]
        .some((value) => String(value || '').toLowerCase().includes(query));
      if (!matchesSearch) return false;
      if (recoveryQueueFilter === 'active' && !isActive) return false;
      if (recoveryQueueFilter === 'exact' && !exactCount) return false;
      if (recoveryQueueFilter === 'uncertain' && !candidates.some((row) => row.identity.identityClass !== 'exact_page_asin')) return false;
      if (recoveryQueueFilter === 'ready_to_review' && !selectableCount) return false;
      if (recoveryQueueFilter === 'retry' && !(['pending_authorization', 'manual_review_required', 'unavailable'].includes(job.status) && job.attempts < 4)) return false;
      if (recoveryQueueFilter === 'attached' && !candidates.some((row) => row.candidate.attached_to_listing)) return false;
      return true;
    });
    const priority = (row) => (row.isActive ? 100 : 0) + (row.exactCount ? 20 : 0) + Math.min(row.selectableCount, 10);
    return rows.sort((a, b) => priority(b) - priority(a) || Number(b.job.id) - Number(a.job.id));
  }, [imageRecoveryJobs, recoveryQueueFilter, recoverySearch]);

  const selectedRecoveryRows = useMemo(() => imageRecoveryJobs.flatMap((job) => (job.candidates || []).map((candidate, index) => ({
    key: `${job.id}:${index}`, job, candidate, index,
    identity: vineRecoveryCandidateIdentity(job, candidate),
  }))).filter((row) => selectedRecoveryCandidates.includes(row.key) && row.identity.canAttach && !row.candidate.attached_to_listing && row.candidate.operator_state !== 'rejected'), [imageRecoveryJobs, selectedRecoveryCandidates]);

  const attachSelectedRecoveryCandidates = async () => {
    const selected = selectedRecoveryRows.slice(0, 20);
    if (!selected.length || selected.length > 20) return;
    setBulkRecoveryBusy(true);
    let attached = 0;
    const failed = [];
    try {
      for (const row of selected) {
        try {
          await attachVineImageRecoveryCandidate(row.job.id, row.index);
          attached += 1;
          setSelectedRecoveryCandidates((current) => current.filter((key) => key !== row.key));
        } catch (error) {
          failed.push(`${row.job.asin}: ${error.message || 'attach failed'}`);
        }
      }
      await Promise.all([loadImageRecoveryJobs(), loadBatches(activeBatch?.id)]);
      if (failed.length) toast.error(`${attached} added as pending references; ${failed.length} failed. ${failed[0]}`);
      else toast.success(`${attached} candidate${attached === 1 ? '' : 's'} added as pending references. Identity, rights and marketplace eligibility remain separate reviews.`);
    } finally {
      setBulkRecoveryBusy(false);
    }
  };

  const items = activeBatch?.items || [];
  const hasSelection = selectedIds.length > 0;
  const duplicateCount = activeBatch?.stats_json?.rows_duplicate ?? items.filter(isDuplicateVineRow).length;
  const newCount = activeBatch?.stats_json?.rows_new ?? Math.max((activeBatch?.parsed_count || items.length) - duplicateCount, 0);
  const filteredItems = useMemo(() => {
    const normalizedFilter = String(filterMode || 'all');
    return items.filter((item) => {
      if (normalizedFilter === 'all') return true;
      if (normalizedFilter === 'new') return !isDuplicateVineRow(item);
      if (normalizedFilter === 'eligible') return item.eligibility_status === 'eligible' && !isDuplicateVineRow(item);
      if (normalizedFilter === 'locked') return String(item.eligibility_status || '').startsWith('locked_until_');
      if (normalizedFilter === 'cancelled') return item.eligibility_status === 'cancelled';
      if (normalizedFilter === 'duplicates') return isDuplicateVineRow(item);
      if (normalizedFilter === 'drafts_created') return Boolean(linkedListingId(item));
      if (normalizedFilter === 'not_created') return !linkedListingId(item);
      if (normalizedFilter === 'needs_images') return getVineImageStatus(item) === 'needs_images';
      return true;
    });
  }, [filterMode, items]);
  const filteredSelection = useMemo(() => filteredItems.filter((item) => selectedIds.includes(item.id)), [filteredItems, selectedIds]);
  const selectedFilteredIds = filteredSelection.map((item) => item.id);

  const toggleRow = (id) => {
    setSelectedIds((current) => (current.includes(id) ? current.filter((value) => value !== id) : [...current, id]));
  };

  useEffect(() => {
    setSelectedIds((current) => current.filter((id) => filteredItems.some((item) => item.id === id)));
  }, [filteredItems]);

  const exportSkippedRows = () => {
    const csv = buildSkippedCsv(items);
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = href;
    anchor.download = `vine-import-${activeBatch?.id || 'rows'}.csv`;
    anchor.click();
    URL.revokeObjectURL(href);
  };

  if (!canAccess) {
    return (
      <AppShell active="/imports/vine" title="Vine Import" autonomousConfig={autonomousConfig} onToggleAutonomous={async () => {
        await toggleAutonomousMode(!autonomousConfig.autonomous_mode);
        await reload();
      }}>
        <EmptyState title="Access restricted" description="Amazon Vine import is only available to approved internal users when the feature flag is enabled." />
      </AppShell>
    );
  }

  return (
    <AppShell
      active="/imports/vine"
      title="Amazon Vine Import"
      autonomousConfig={autonomousConfig}
      onToggleAutonomous={async () => {
        await toggleAutonomousMode(!autonomousConfig.autonomous_mode);
        await reload();
      }}
    >
      <PageHeader
        eyebrow="Imports"
        breadcrumbs={[{ label: 'Imports' }, { label: 'Amazon Vine', active: true }]}
        title="Amazon Vine Import"
        description="Import Amazon Vine itemized reports and create robust draft listings, including rows marked locked/cancelled when needed."
        actions={
          <div className="flex gap-2">
            <Button href="/inventory" variant="outline">
              Back to inventory
            </Button>
            <Button onClick={() => fileInputRef.current?.click()} disabled={uploading}>
              {uploading ? 'Uploading...' : 'Upload report'}
            </Button>
          </div>
        }
      />

      <PageFrame>
      <PageSplit columnsClassName="xl:grid-cols-[minmax(0,1fr)_340px]">
      <PageMain>
      <CollapsiblePanel title="Vine image recovery review" description="Prioritize active drafts, compare each requested ASIN with captured page evidence, then add selected files only as pending references. This does not approve identity, image rights, or publication eligibility." badge={`${imageRecoveryJobs.length} recovery jobs`}>
        {!imageRecoveryJobs.length ? <p className="text-sm text-[#667085]">No image recovery requests are queued.</p> : <div className="space-y-4">
          <div className="flex flex-wrap items-end gap-3 rounded-xl border border-[#e4e7ec] bg-white p-3">
            <label className="min-w-[220px] flex-1 text-xs font-medium text-[#344054]">Find product or ASIN
              <input value={recoverySearch} onChange={(event) => setRecoverySearch(event.target.value)} placeholder="Search title, ASIN, listing ID" className="mt-1 w-full rounded-lg border border-[#d0d5dd] px-3 py-2 text-sm" />
            </label>
            <label className="text-xs font-medium text-[#344054]">Review filter
              <select value={recoveryQueueFilter} onChange={(event) => setRecoveryQueueFilter(event.target.value)} className="mt-1 block rounded-lg border border-[#d0d5dd] bg-white px-3 py-2 text-sm">
                <option value="priority">Priority order</option><option value="active">Unarchived drafts</option><option value="exact">Exact page ASIN</option><option value="uncertain">Uncertain identity</option><option value="ready_to_review">Candidates selectable for review</option><option value="retry">Retry eligible</option><option value="attached">Already attached</option>
              </select>
            </label>
            <Button size="sm" variant="outline" disabled={!recoveryQueue.length || bulkRecoveryBusy || selectedRecoveryCandidates.length >= 20} onClick={() => {
              const keys = recoveryQueue.flatMap(({ job, candidates }) => candidates.filter((row) => row.identity.canAttach && !row.candidate.attached_to_listing && row.candidate.operator_state !== 'rejected').map((row) => `${job.id}:${row.index}`));
              setSelectedRecoveryCandidates((current) => Array.from(new Set([...current, ...keys])).slice(0, 20));
            }}>Select visible attachable (max 20)</Button>
            <Button size="sm" disabled={!selectedRecoveryRows.length || selectedRecoveryRows.length > 20 || bulkRecoveryBusy} onClick={attachSelectedRecoveryCandidates}>{bulkRecoveryBusy ? 'Adding references…' : `Add selected as pending references (${selectedRecoveryRows.length})`}</Button>
            <span className="text-xs text-[#667085]">{recoveryQueue.length} jobs shown · {selectedRecoveryRows.length} valid selections</span>
          </div>
          {recoveryQueue.length ? recoveryQueue.map(({ job, candidates, exactCount }) => <div key={job.id} className="rounded-xl border border-[#e4e7ec] bg-white p-4">
            <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-[220px] flex-1">
                <p className="font-semibold text-[#101828]">{job.listing?.title || job.title_hint || job.asin} <span className="text-xs font-normal text-[#667085]">· requested ASIN {job.asin}</span></p>
                <p className="mt-1 text-xs text-[#667085]">{job.listing ? `Listing #${job.listing.id} · ${job.listing.status} · ${job.listing.gallery_count} gallery item(s)` : 'No linked listing'} · Recovery: {job.status} · Attempts: {job.attempts} · {exactCount} exact page-ASIN candidate(s) · rights unverified</p>
              </div>
              <div className="flex flex-wrap gap-3 text-xs">
                {job.listing_id ? <Link className="text-blue-700 underline" href={`/listings/${job.listing_id}`}>Open listing editor</Link> : null}
                {['pending_authorization', 'manual_review_required', 'unavailable'].includes(job.status) && job.attempts < 4 ? <Button size="sm" variant="outline" onClick={async () => { try { await retryVineImageRecoveryJob(job.id); await loadImageRecoveryJobs(); toast.success('Recovery request queued for its bounded retry.'); } catch (error) { toast.error(error.message || 'Could not queue retry.'); } }}>Retry eligible job</Button> : null}
              </div>
            </div>
            {job.last_error ? <p className="mb-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900">{job.last_error}</p> : null}
            {job.listing?.ebay_blockers?.length ? <div className="mb-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2"><p className="text-xs font-semibold text-amber-900">Stored eBay blockers ({job.listing.ebay_readiness})</p>{job.listing.ebay_blockers.map((blocker, index) => <p key={`${blocker.code}-${index}`} className="mt-1 text-xs text-amber-900">{blocker.code ? `${blocker.code}: ` : ''}{blocker.message}</p>)}</div> : job.listing?.ebay_readiness && job.listing.ebay_readiness !== 'not_checked' ? <p className="mb-3 text-xs text-[#667085]">Stored eBay readiness: {job.listing.ebay_readiness}; refresh preflight in the editor before publication.</p> : null}
            {candidates.length ? <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{candidates.map(({ candidate, index, identity }) => {
              const selectionKey = `${job.id}:${index}`;
              const canSelect = identity.canAttach && !candidate.attached_to_listing && candidate.operator_state !== 'rejected' && !!job.listing_id;
              const evidence = candidate.identity_evidence || {};
              const pageTitle = evidence.source_page_title || evidence.manufacturer_title || candidate.source_title;
              const variant = evidence.selected_variant || evidence.gallery_source_evidence?.selected_variant || evidence.variant || evidence.variant_identity || candidate.variant_evidence;
              const evidenceNote = evidence.reason || evidence.caution || evidence.identity_caution;
              const pageUrl = candidate.source_page_url || job.page_evidence?.source_url;
              const matchLabel = identity.identityClass === 'exact_page_asin' ? 'Exact page ASIN match' : identity.identityClass === 'different_page_asin_review' ? 'Different page ASIN · manual variant review' : 'Page ASIN not established';
              return <div key={`${candidate.image_id}-${index}`} className="rounded-lg border border-[#eaecf0] p-2">
                <div className="mb-2 flex items-center justify-between gap-2"><label className={`flex items-center gap-2 text-xs font-medium ${canSelect ? 'text-[#344054]' : 'text-[#98a2b3]'}`}><input type="checkbox" checked={selectedRecoveryCandidates.includes(selectionKey)} disabled={!canSelect || bulkRecoveryBusy} onChange={(event) => setSelectedRecoveryCandidates((current) => event.target.checked ? Array.from(new Set([...current, selectionKey])).slice(0, 20) : current.filter((key) => key !== selectionKey))} />Select for review</label><span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] font-semibold text-slate-700">{candidate.operator_state || 'pending review'}</span></div>
                <img src={toThumbnailImageUrl(candidate.storage_path, 240, 240)} alt={`Candidate ${index + 1} for requested ASIN ${job.asin}`} className="h-40 w-full rounded-md bg-slate-50 object-contain" />
                <p className={`mt-2 text-xs font-semibold ${identity.tone === 'warning' ? 'text-amber-800' : 'text-emerald-800'}`}>{matchLabel}</p>
                <p className={`mt-1 text-xs ${identity.tone === 'warning' ? 'text-amber-800' : 'text-[#475467]'}`}>{identity.message}</p>
                <dl className="mt-2 space-y-1 text-[11px] text-[#667085]">
                  <div><dt className="inline font-semibold">Page ASIN: </dt><dd className="inline">{identity.pageAsin || 'not recorded'}</dd></div>
                  {pageTitle ? <div><dt className="inline font-semibold">Page/product title: </dt><dd className="inline">{String(pageTitle)}</dd></div> : null}
                  {variant ? <div><dt className="inline font-semibold">Variant evidence: </dt><dd className="inline">{typeof variant === 'string' ? variant : JSON.stringify(variant)}</dd></div> : null}
                  {evidenceNote ? <div><dt className="inline font-semibold">Evidence note: </dt><dd className="inline">{String(evidenceNote)}</dd></div> : null}
                  <div><dt className="inline font-semibold">File SHA-256: </dt><dd className="inline">{candidate.sha256 ? `${candidate.sha256.slice(0, 16)}…` : 'not recorded'}</dd></div>
                  <div><dt className="inline font-semibold">Rights: </dt><dd className="inline">unverified · reference only</dd></div>
                </dl>
                {pageUrl ? <a className="mt-2 inline-block text-xs text-blue-700 underline" href={pageUrl} target="_blank" rel="noreferrer">Inspect source page</a> : null}
                {candidate.operator_state === 'rejected' ? <p className="mt-2 text-xs font-medium text-slate-500">Rejected; candidate and source media are retained for audit.</p> : candidate.attached_to_listing ? <div className="mt-2 flex flex-wrap items-center gap-2"><p className="text-xs font-medium text-emerald-700">Attached as a pending reference; existing approved gallery was preserved.</p><Button size="sm" variant="ghost" disabled={busyAction !== '' || bulkRecoveryBusy} onClick={() => reviewRecoveryCandidate(job, index, 'reject')}>Reject candidate</Button></div> : <div className="mt-2 flex gap-2">{job.listing_id ? <Button size="sm" variant="outline" disabled={busyAction !== '' || bulkRecoveryBusy || !identity.canAttach} onClick={() => reviewRecoveryCandidate(job, index, 'attach')}>Add to draft for review</Button> : <span className="text-xs text-amber-800">No linked listing; candidate remains queued.</span>}<Button size="sm" variant="ghost" disabled={busyAction !== '' || bulkRecoveryBusy} onClick={() => reviewRecoveryCandidate(job, index, 'reject')}>Reject</Button></div>}
                {candidate.attached_to_listing && candidate.operator_state !== 'rejected' ? <p className="mt-2 text-[11px] text-[#667085]">Use the listing editor to manage gallery order. A reference stays excluded from publishable media until its separate eligibility requirements pass.</p> : null}
              </div>;
            })}</div> : <p className="text-xs text-[#667085]">No candidate images saved yet.</p>}
          </div>) : <p className="rounded-xl border border-dashed border-[#d0d5dd] p-6 text-sm text-[#667085]">No jobs match this search or filter.</p>}
        </div>}
      </CollapsiblePanel>
      <CollapsiblePanel
        title="Upload"
        description="Accepted formats: .xlsx and .csv preferred, .pdf supported with required preflight review."
        defaultOpen
        badge={activeBatch ? `Batch #${activeBatch.id}` : 'No batch'}
      >
        <div className="mb-3 rounded-[12px] border border-[#d9e2ef] bg-[#f8fbff] px-4 py-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <p className="text-sm font-semibold text-[#101828]">Vine pricing recovery</p>
              <p className="mt-1 max-w-3xl text-xs leading-5 text-[#667085]">PosterPro recovers stored source evidence and performs bounded read-only eBay asking-price research. Asking prices and Vine ETV remain references; this action never changes the listing price, approves, or publishes an item.</p>
              {vinePricingStatus?.counts ? <p className="mt-2 text-xs text-[#344054]">Active {vinePricingStatus.counts.active_vine_listings} · positive asks {vinePricingStatus.counts.positive_asking_price} · suggestions {vinePricingStatus.counts.suggested_price} · Amazon references {vinePricingStatus.counts.amazon_reference_price} · ETV records {vinePricingStatus.counts.imported_etv} · no usable price evidence {vinePricingStatus.counts.no_usable_price_evidence} · stale research {vinePricingStatus.counts.stale_research}</p> : <p className="mt-2 text-xs text-[#667085]">Pricing recovery status is loading.</p>}
              {vinePricingStatus?.recovery_jobs ? <p className="mt-1 text-xs text-[#667085]">Jobs — queued {vinePricingStatus.recovery_jobs.AUTO_QUEUED || 0}, working {vinePricingStatus.recovery_jobs.AUTO_PROCESSING || 0}, completed {vinePricingStatus.recovery_jobs.AUTO_COMPLETED || 0}, blocked {vinePricingStatus.recovery_jobs.AUTO_BLOCKED || 0}, failed {vinePricingStatus.recovery_jobs.AUTO_FAILED || 0}</p> : null}
            </div>
            <div className="flex gap-2">
              <Button type="button" variant="outline" size="sm" disabled={vinePricingBusy} onClick={() => loadVinePricingStatus().catch((error) => toast.error(error.message))}>Refresh status</Button>
              <Button type="button" size="sm" disabled={vinePricingBusy} onClick={startVinePricingRecovery}>{vinePricingBusy ? 'Queueing…' : 'Repair Missing Vine Prices'}</Button>
            </div>
          </div>
        </div>
        <div className="mb-3 rounded-[12px] border border-[#e4e7ec] bg-[#f9fafb] px-4 py-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="text-sm font-semibold text-[#101828]">6-month eligibility lock</p>
              <p className="mt-1 text-xs text-[#667085]">
                Keep this on to enforce lock windows. Turn it off to treat lock dates as informational only; rows still draft and keep their &quot;Eligible After&quot; date for reference.
              </p>
            </div>
            <label className="inline-flex items-center gap-2 text-sm font-medium text-[#344054]">
              <input
                type="checkbox"
                checked={!!enforceSixMonthLock}
                onChange={async (event) => {
                  const nextValue = event.target.checked;
                  setEnforceSixMonthLock(nextValue);
                  try {
                    await updateCurrentUser({ vine_enforce_six_month_lock: nextValue });
                    await refreshUser();
                    toast.success(nextValue ? '6-month lock enforcement enabled.' : '6-month lock enforcement disabled.');
                  } catch (error) {
                    setEnforceSixMonthLock((user?.vine_enforce_six_month_lock ?? true));
                    toast.error(error.message || 'Failed to update Vine lock preference.');
                  }
                }}
              />
              Enforce 6-month lock
            </label>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3 rounded-[12px] border border-dashed border-[#d0d5dd] bg-white px-4 py-5">
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.csv,.pdf"
            className="hidden"
            onChange={async (event) => {
      const file = event.target.files?.[0];
      if (!file) return;
      setUploading(true);
      setWorkflowStage('Uploading and parsing the Vine report…');
      try {
        const batch = await uploadVineReport(file);
        setWorkflowStage(`Batch #${batch.id} created. Waiting for its automatic draft build…`);
        setActiveBatch(batch);
        setSelectedIds([]);
        const duplicateRows = Number(batch?.stats_json?.rows_duplicate || 0);
        const newRows = Number(batch?.stats_json?.rows_new || 0);
                toast.success(
                  duplicateRows
                ? `Vine report parsed (${newRows} new, ${duplicateRows} duplicate row${duplicateRows === 1 ? '' : 's'} ignored).`
                : 'Vine report parsed.',
                );
                setWorkflowStage(`Batch #${batch.id} uploaded. Waiting for draft generation…`);
                const completedBatch = await waitForAutoBuild(batch.id);
                setLastDraftListingIds((completedBatch?.items || []).map(linkedListingId).filter(Boolean));
                setFilterMode('new');
                await loadBatches(batch.id);
                setWorkflowStage(`Batch #${batch.id} ready for review.`);
              } catch (error) {
                if (String(error.message || '').includes('Vine draft generation is still running')) {
                  await loadBatches(batch?.id || null);
                  setWorkflowStage(`Batch #${batch?.id} is saved and still building drafts. You can leave this page; check Draft build in Import History for progress.`);
                  toast('The import is saved. Draft creation is continuing in the background.');
                } else {
                  toast.error(error.message);
                  setWorkflowStage(`Vine import failed: ${error.message || 'unknown error'}`);
                }
              } finally {
                setUploading(false);
                event.target.value = '';
              }
            }}
          />
          <div>
            <p className="text-sm font-medium text-[#101828]">Upload Amazon Vine itemized report</p>
            <p className="mt-1 text-sm text-[#667085]">Use XLSX or CSV when possible. PDF imports stay in manual-review mode until you verify the parse.</p>
            {workflowStage ? <p className="mt-2 text-sm font-medium text-[#2563eb]">{workflowStage}</p> : null}
          </div>
          <div className="ml-auto">
            <StatusPill status={uploading || busyAction ? 'info' : 'default'} label={uploading ? 'Uploading' : busyAction ? 'Working' : 'Idle'} />
          </div>
        </div>
      </CollapsiblePanel>
      {loadError ? <ErrorState title="Could not load Vine imports" description={loadError} action={<Button variant="outline" onClick={() => loadBatches(activeBatch?.id || null)}>Retry</Button>} /> : null}
      {loading ? <LoadingSkeleton lines={4} className="mb-4" /> : null}

      </PageMain>

      <PageAside>
      <PageBand className="space-y-3">
        <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--pp-shell-soft-copy)]">Batch context</p>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-1">
          <div className="rounded-[16px] border border-[var(--pp-border)] bg-white p-4">
            <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--pp-shell-soft-copy)]">Active batch</p>
            <p className="mt-2 text-sm font-semibold text-[var(--pp-text)]">{activeBatch ? `Batch #${activeBatch.id}` : 'No batch selected'}</p>
            <p className="mt-1 text-sm text-[var(--pp-muted)]">{activeBatch?.filename || 'Upload or open a batch to continue.'}</p>
          </div>
          <div className="rounded-[16px] border border-[var(--pp-border)] bg-white p-4">
            <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--pp-shell-soft-copy)]">Review scope</p>
            <p className="mt-2 text-sm font-semibold text-[var(--pp-text)]">{String(filterMode || 'all').replaceAll('_', ' ')}</p>
            <p className="mt-1 text-sm text-[var(--pp-muted)]">{filteredItems.length} visible row{filteredItems.length === 1 ? '' : 's'} in the current filter.</p>
          </div>
        </div>
      </PageBand>

      <CollapsiblePanel title="Import History" description="Recent private Vine imports for this account." defaultOpen={false} badge={`${batches.length} batches`}>
        {batchDetailError ? (
          <div role="alert" className="mb-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
            <span>Could not open the selected Vine import: {batchDetailError}</span>
            <Button size="sm" variant="outline" disabled={!failedBatchId || !!loadingBatchId} onClick={() => openImportBatch({ id: failedBatchId })}>Retry batch #{failedBatchId}</Button>
          </div>
        ) : null}
        <div className="mb-3 flex justify-end">
          <Button size="sm" variant="outline" disabled={loading} onClick={() => loadBatches(activeBatch?.id || null)}>Refresh import history</Button>
        </div>
        <VineImportHistoryTable
          batches={batches}
          activeBatchId={activeBatch?.id}
          loadingBatchId={loadingBatchId}
          onSelect={openImportBatch}
          emptyState={<EmptyState title="No imports yet" description="Upload your first Vine report to begin the preflight review." className="border-0 p-0 py-6" />}
        />
      </CollapsiblePanel>
      </PageAside>
      </PageSplit>
      </PageFrame>

      <CollapsiblePanel
        title="Preflight Review"
        description="Review parsed rows before creating inventory or drafts. For this workflow, locked/cancelled rows can still be drafted so nothing gets stranded."
        defaultOpen
        badge={activeBatch ? `${filteredItems.length} visible` : 'No active batch'}
      >
        {activeBatch ? (
          <>
            {!enforceSixMonthLock ? (
              <div className="mb-3 rounded-[10px] border border-[#fec84b] bg-[#fffaeb] px-3 py-2 text-xs text-[#7a2e0e]">
                Lock enforcement is currently off for your account. Lock dates are recorded for reference only; rows still flow into drafts while keeping their <strong>Eligible After</strong> date visible.
              </div>
            ) : null}
            <div className="mb-4 flex flex-wrap items-center gap-2">
              <Button size="sm" variant={filterMode === 'all' ? 'default' : 'outline'} onClick={() => setFilterMode('all')}>
                All ({items.length})
              </Button>
              <Button size="sm" variant={filterMode === 'new' ? 'default' : 'outline'} onClick={() => setFilterMode('new')}>
                New ({newCount})
              </Button>
              <Button size="sm" variant={filterMode === 'eligible' ? 'default' : 'outline'} onClick={() => setFilterMode('eligible')}>
                Eligible ({activeBatch.eligible_count})
              </Button>
              {enforceSixMonthLock ? (
                <Button size="sm" variant={filterMode === 'locked' ? 'default' : 'outline'} onClick={() => setFilterMode('locked')}>
                  Locked ({activeBatch.locked_count})
                </Button>
              ) : null}
              <Button size="sm" variant={filterMode === 'cancelled' ? 'default' : 'outline'} onClick={() => setFilterMode('cancelled')}>
                Cancelled ({activeBatch.cancelled_count})
              </Button>
              <Button size="sm" variant={filterMode === 'duplicates' ? 'default' : 'outline'} onClick={() => setFilterMode('duplicates')}>
                Duplicates ignored ({duplicateCount})
              </Button>
              <Button size="sm" variant={filterMode === 'drafts_created' ? 'default' : 'outline'} onClick={() => setFilterMode('drafts_created')}>
                Drafts created ({items.filter((item) => linkedListingId(item)).length})
              </Button>
              <Button size="sm" variant={filterMode === 'needs_images' ? 'default' : 'outline'} onClick={() => setFilterMode('needs_images')}>
                Needs images ({items.filter((item) => getVineImageStatus(item) === 'needs_images').length})
              </Button>
              {activeBatch.source_type === 'pdf' ? <StatusPill status="warning" label="PDF requires review" /> : null}
            </div>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-[#667085]">
              <span className="font-medium text-[#344054]">Showing {filteredItems.length} of {items.length} rows</span>
              {filterMode !== 'all' ? (
                <Button size="sm" variant="ghost" onClick={() => setFilterMode('all')}>
                  Clear filter
                </Button>
              ) : null}
            </div>

            <div className="mb-4 flex flex-wrap items-center gap-2 rounded-[12px] border border-[#e5e7eb] bg-white px-4 py-3">
                <span className="text-sm font-medium text-[#101828]">{selectedIds.length} selected</span>
                <Button size="sm" variant="outline" onClick={() => setSelectedIds(filteredItems.map((item) => item.id))} disabled={!filteredItems.length}>
                  Select all
                </Button>
                <Button size="sm" variant="outline" onClick={() => setSelectedIds([])} disabled={!hasSelection}>
                  Clear
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    setBusyAction('media');
                    try {
                      const result = await fetchVineMedia(activeBatch.id, selectedFilteredIds);
                      await loadBatches(activeBatch.id);
                      const fetched = Number(result?.fetched || 0);
                      const blocked = Number(result?.blocked || 0);
                      if (fetched && !blocked) {
                        toast.success(`Image lookup finished (${fetched} fetched).`);
                      } else if (fetched && blocked) {
                        toast.success(`Image lookup finished (${fetched} fetched, ${blocked} blocked).`);
                      } else if (blocked) {
                        toast.error(`Image lookup blocked for ${blocked} item(s). Check the Amazon ASIN, manual URL, or bridge/session availability, then retry.`);
                      } else {
                        toast.success('Image lookup finished.');
                      }
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Fetch Amazon images
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    setBusyAction('repair-images');
                    try {
                      const result = await repairVineImages(activeBatch.id, selectedFilteredIds);
                      await loadBatches(activeBatch.id);
                      const updated = Number(result?.updated || 0);
                      const removedUnsafe = Number(result?.removed_unsafe || 0);
                      toast.success(
                        removedUnsafe || updated
                          ? `Image repair finished (${updated} listings refreshed, ${removedUnsafe} unsafe image(s) removed).`
                          : 'Image repair finished.',
                      );
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Repair Amazon images
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !activeBatch}
                  onClick={async () => {
                    setBusyAction('refresh-metadata');
                    try {
                      const result = await refreshVineDraftMetadata(activeBatch.id);
                      await loadBatches(activeBatch.id);
                      toast.success(
                        `Draft metadata refreshed: ${Number(result?.updated || 0)} updated, ${Number(result?.missing_facts || 0)} missing-fact row(s).`,
                      );
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Refresh categories & condition
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    setBusyAction('repair-ebay');
                    try {
                      const results = await Promise.all(
                        filteredSelection.map((item) =>
                          applyEbayLaunchRepair(item.id, { apply_category_suggestion: true, validate_images: true }),
                        ),
                      );
                      const applied = results.filter(Boolean).length;
                      await loadBatches(activeBatch.id);
                      toast.success(`Applied safe eBay repairs to ${applied} row${applied === 1 ? '' : 's'}.`);
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Apply safe eBay repairs
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    const manualUrl = window.prompt('Paste Amazon product URL to use for selected rows');
                    if (!manualUrl) return;
                    setBusyAction('manual-url');
                    try {
                      await Promise.all(
                        filteredSelection.map((item) =>
                          updateVineItem(item.id, { manual_amazon_url: manualUrl.trim() }).then(() => retryVineItemDiscovery(item.id)),
                        ),
                      );
                      await loadBatches(activeBatch.id);
                      toast.success('Manual Amazon URL saved and discovery retried.');
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Set manual Amazon URL + retry
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    setBusyAction('retry-discovery');
                    try {
                      await Promise.all(filteredSelection.map((item) => retryVineItemDiscovery(item.id)));
                      await loadBatches(activeBatch.id);
                      toast.success('Discovery retried for selected rows.');
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Retry match/image discovery
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    setBusyAction('inventory');
                    try {
                      await createVineInventory(activeBatch.id, selectedFilteredIds, true, true);
                      await loadBatches(activeBatch.id);
                      toast.success('Inventory records created.');
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Create inventory records
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !activeBatch}
                  onClick={async () => {
                    if (!activeBatch) return;
                    await runAutoBuild(activeBatch.id, { newOnly: true, includeCancelled: true });
                  }}
                >
                  Auto-build new drafts
                </Button>
                <Button
                  size="sm"
                  disabled={!!busyAction || !selectedFilteredIds.length}
                  onClick={async () => {
                    setBusyAction('drafts');
                    try {
                      const chunkSize = 5;
                      const chunks = [];
                      for (let index = 0; index < selectedFilteredIds.length; index += chunkSize) {
                        chunks.push(selectedFilteredIds.slice(index, index + chunkSize));
                      }

                      let totalCreated = 0;
                      let totalUpdated = 0;
                      let totalSkipped = 0;
                      let combinedListingIds = [];

                      for (let index = 0; index < chunks.length; index += 1) {
                        const chunk = chunks[index];
                        setDraftProgress({ current: index + 1, total: chunks.length });
                        const result = await createVineDrafts(activeBatch.id, chunk, {
                          fetchMediaFirst: false,
                          requireMediaForAsin: false,
                          allowDraftsWithoutMedia: true,
                          includeCancelled: true,
                        });
                        totalCreated += Number(result?.created || 0);
                        totalUpdated += Number(result?.updated || 0);
                        totalSkipped += Number(result?.skipped || 0);
                        const listingIds = result?.listing_ids || result?.created_listing_ids || [];
                        if (Array.isArray(listingIds) && listingIds.length) {
                          combinedListingIds = [...combinedListingIds, ...listingIds];
                        }
                      }

                      setLastDraftListingIds(combinedListingIds);
                      await loadBatches(activeBatch.id);
                      toast.success(`Listing drafts ready (${totalCreated} created, ${totalUpdated} updated, ${totalSkipped} skipped).`);
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setDraftProgress(null);
                      setBusyAction('');
                    }
                  }}
                >
                  {busyAction === 'drafts' && draftProgress
                    ? `Generating drafts ${draftProgress.current}/${draftProgress.total}...`
                    : 'Fetch images + generate drafts'}
                </Button>
                <Button size="sm" variant="outline" onClick={exportSkippedRows}>
                  Export skipped/error rows
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!!busyAction || !hasSelection}
                  onClick={async () => {
                    setBusyAction('reviewed');
                    try {
                      await Promise.all(filteredSelection.map((item) => updateVineItem(item.id, { reviewed: true })));
                      await loadBatches(activeBatch.id);
                      toast.success('Marked as reviewed.');
                    } catch (error) {
                      toast.error(error.message);
                    } finally {
                      setBusyAction('');
                    }
                  }}
                >
                  Mark as reviewed
                </Button>
                {lastDraftListingIds.length ? (
                  <>
                    {lastDraftListingIds.slice(0, 6).map((listingId) => (
                      <Button key={listingId} href={`/listings/${listingId}`} size="sm" variant="outline">
                        Open draft #{listingId}
                      </Button>
                    ))}
                    <Button href="/listings" size="sm" variant="outline">
                      Open all listings
                    </Button>
                  </>
                ) : (
                  <Button href="/listings" size="sm" variant="outline">
                    Open listings
                  </Button>
                )}
              </div>

            <DataTable
              columns={[
                { key: 'status', label: 'Status', render: (item) => <StatusPill status={item.eligibility_status.includes('locked') ? 'warning' : item.eligibility_status} label={item.eligibility_status.replace('locked_until_', 'Locked until ')} /> },
                { key: 'import_state', label: 'Import State', render: (item) => isDuplicateVineRow(item) ? <StatusPill status="default" label="Duplicate" /> : <StatusPill status="success" label="New" /> },
                { key: 'product_name', label: 'Product Name', cellClassName: 'min-w-[240px]', render: (item) => <div><p className="font-medium text-[#101828]">{item.product_name || 'Untitled item'}</p>{item.restricted_review_required ? <p className="mt-1 text-xs text-[#b42318]">{(item.restricted_reasons || []).join(', ')}</p> : null}</div> },
                { key: 'asin', label: 'ASIN' },
                { key: 'brand', label: 'Brand' },
                { key: 'category', label: 'Category' },
                { key: 'order_number', label: 'Order Number' },
                { key: 'order_type', label: 'Order Type' },
                { key: 'order_date', label: 'Order Date', render: (item) => formatDate(item.order_date) },
                { key: 'shipped_date', label: 'Shipped Date', render: (item) => formatDate(item.shipped_date) },
                { key: 'cancelled_date', label: 'Cancelled Date', render: (item) => formatDate(item.cancelled_date) },
                { key: 'estimated_tax_value', label: 'Estimated Tax Value', render: (item) => item.estimated_tax_value == null ? '—' : `$${Number(item.estimated_tax_value).toFixed(2)}` },
                { key: 'eligible_after', label: 'Eligible After', render: (item) => formatDate(item.eligible_after) },
                { key: 'match_status', label: 'Amazon Match', render: (item) => <StatusPill status={item.amazon_match_status || 'default'} label={item.amazon_match_status || 'pending'} /> },
                { key: 'image_status', label: 'Image Status', render: (item) => <StatusPill status={item.media_status || 'default'} label={item.media_status || 'pending'} /> },
                { key: 'draft_status', label: 'Draft Status', render: (item) => linkedListingId(item) ? <StatusPill status="success" label="Created" /> : <StatusPill status="default" label="Not created" /> },
                { key: 'manual_amazon_url', label: 'Manual URL', render: (item) => item.manual_amazon_url ? 'Set' : '—' },
              ]}
              rows={filteredItems}
              rowKey={(row) => row.id}
              selectedRows={selectedIds}
              onToggleRow={toggleRow}
              allSelected={filteredItems.length > 0 && selectedIds.length === filteredItems.length}
              onToggleAll={() => setSelectedIds(selectedIds.length === filteredItems.length ? [] : filteredItems.map((item) => item.id))}
              emptyState={<EmptyState title="No parsed rows" description="Upload a Vine report to populate the preflight review table." className="border-0 p-0 py-6" />}
            />
          </>
        ) : (
          <EmptyState title="No active batch" description="Select an import from history or upload a new report to review parsed Vine rows." className="border-0 p-0 py-6" />
        )}
      </CollapsiblePanel>
    </AppShell>
  );
}

VineImportPage.requireAuth = true;
