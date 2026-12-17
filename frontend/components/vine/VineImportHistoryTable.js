import Button from '../ui/button';
import DataTable from '../ui/data-table';
import StatusPill from '../ui/status-pill';

function formatDate(value) {
  if (!value) return '—';
  return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric' }).format(new Date(value));
}

export default function VineImportHistoryTable({ batches, activeBatchId, loadingBatchId, onSelect, emptyState }) {
  return (
    <DataTable
      columns={[
        { key: 'filename', label: 'Filename' },
        { key: 'uploaded', label: 'Uploaded', render: (row) => formatDate(row.created_at) },
        { key: 'parsed', label: 'Parsed rows', render: (row) => row.parsed_count },
        { key: 'eligible', label: 'Eligible', render: (row) => row.eligible_count },
        { key: 'locked', label: 'Locked', render: (row) => row.locked_count },
        { key: 'cancelled', label: 'Cancelled', render: (row) => row.cancelled_count },
        { key: 'drafts', label: 'Drafts created', render: (row) => row.drafts_created_count || 0 },
        {
          key: 'draft_build',
          label: 'Draft build',
          render: (row) => {
            const state = String(row.stats_json?.auto_build_status || 'not_started').replaceAll('_', ' ');
            const error = row.stats_json?.auto_build_error;
            const tone = state === 'complete' ? 'success' : state === 'failed' ? 'error' : ['queued', 'processing'].includes(state) ? 'info' : 'default';
            return <div><StatusPill status={tone} label={state} />{error ? <p className="mt-1 max-w-[220px] text-xs text-red-700">{error}</p> : null}</div>;
          },
        },
        { key: 'status', label: 'Status', render: (row) => <StatusPill status={row.status} label={row.status} /> },
        {
          key: 'open',
          label: 'Open',
          render: (row) => (
            <Button variant="outline" size="sm" disabled={!!loadingBatchId} onClick={(event) => { event.stopPropagation(); onSelect(row); }}>
              {Number(loadingBatchId) === Number(row.id) ? 'Loading…' : Number(activeBatchId) === Number(row.id) ? 'Selected' : 'View'}
            </Button>
          ),
        },
      ]}
      rows={batches}
      rowKey={(row) => row.id}
      onRowClick={onSelect}
      getRowClassName={(row) => `${Number(row.id) === Number(activeBatchId) ? 'bg-blue-50' : ''} ${loadingBatchId ? 'cursor-wait opacity-70' : 'cursor-pointer'}`}
      emptyState={emptyState}
    />
  );
}
