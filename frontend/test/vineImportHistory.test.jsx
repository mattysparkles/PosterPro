import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import VineImportHistoryTable from '../components/vine/VineImportHistoryTable';

const batches = [{
  id: 42,
  filename: 'vine-report.xlsx',
  created_at: '2026-12-01T12:00:00Z',
  parsed_count: 4,
  eligible_count: 3,
  locked_count: 1,
  cancelled_count: 0,
  drafts_created_count: 2,
  status: 'completed',
}];

describe('Vine import history selection', () => {
  it('loads a batch when its row is selected', () => {
    const onSelect = vi.fn();
    render(<VineImportHistoryTable batches={batches} onSelect={onSelect} emptyState="No batches" />);

    fireEvent.click(screen.getByRole('row', { name: /vine-report\.xlsx/ }));

    expect(onSelect).toHaveBeenCalledWith(batches[0]);
  });

  it('does not dispatch twice when the View button is clicked', () => {
    const onSelect = vi.fn();
    render(<VineImportHistoryTable batches={batches} onSelect={onSelect} emptyState="No batches" />);

    fireEvent.click(screen.getByRole('button', { name: 'View' }));

    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith(batches[0]);
  });
});
