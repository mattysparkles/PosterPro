import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import ListingsSortSelect from '../components/listings/workspace/ListingsSortSelect';

describe('Listings sort control', () => {
  it('offers Item ID and selects highest listing IDs first', () => {
    const onChange = vi.fn();
    render(<ListingsSortSelect sortBy="created" sortDir="asc" onChange={onChange} />);

    fireEvent.change(screen.getByRole('combobox', { name: 'Listings sort' }), { target: { value: 'item_number' } });

    expect(onChange).toHaveBeenCalledWith('item_number', 'desc');
    expect(screen.getByRole('option', { name: 'Sort: Item ID' })).toBeInTheDocument();
  });
});
