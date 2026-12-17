import Select from '../../ui/select';

const OPTIONS = [
  ['updated', 'Date updated'],
  ['created', 'Date created'],
  ['item_number', 'Item ID'],
  ['price', 'Price'],
  ['title', 'Title'],
  ['source', 'Source'],
  ['status', 'Status'],
];

export default function ListingsSortSelect({ sortBy, sortDir, onChange, className = '', prefix = 'Sort: ' }) {
  return (
    <Select
      title="Choose the field used to sort listings"
      aria-label="Listings sort"
      value={sortBy}
      onChange={(event) => {
        const nextSortBy = event.target.value;
        // Listing IDs increase as PosterPro creates inventory. Make the
        // intended newest-first order explicit whenever Item # is selected.
        onChange(nextSortBy, nextSortBy === 'item_number' ? 'desc' : sortDir);
      }}
      className={className}
    >
      {OPTIONS.map(([value, label]) => <option key={value} value={value}>{prefix}{label}</option>)}
    </Select>
  );
}
