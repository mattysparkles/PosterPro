import { describe, expect, it } from 'vitest';
import { getServerListingQueue } from '../lib/listing-queue';

describe('catalog queue precedence', () => {
  it('keeps server-returned review rows visible when publication readiness says attention', () => {
    expect(getServerListingQueue({
      queue_bucket: 'review',
      canonical_readiness: { queue: 'NEEDS_ATTENTION', publication_ready: false },
    })).toBe('review');
  });

  it('uses canonical readiness only for older responses without a queue bucket', () => {
    expect(getServerListingQueue({ canonical_readiness: { queue: 'NEEDS_REVIEW' } })).toBe('review');
  });
});
