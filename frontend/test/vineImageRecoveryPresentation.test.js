import { describe, expect, it } from 'vitest';

import { vineRecoveryCandidateIdentity } from '../lib/vineImageRecoveryPresentation';

const job = { asin: 'B0HGLHH7PL' };
const attachable = { available: true, attachable_for_review: true };

describe('Vine image recovery identity presentation', () => {
  it('states that an exact product-page ASIN still needs variation and rights review', () => {
    const result = vineRecoveryCandidateIdentity(job, {
      identity_state: 'asin_verified_variant_unverified',
      identity_evidence: { requested_asin: job.asin, page_asin: job.asin },
      media_identity: attachable,
    });

    expect(result.canAttach).toBe(true);
    expect(result.message).toMatch(/Product page ASIN B0HGLHH7PL matched/);
    expect(result.message).toMatch(/rights remain unverified/i);
  });

  it('labels title-only recovery with a different page ASIN as uncertain', () => {
    const result = vineRecoveryCandidateIdentity(job, {
      identity_state: 'title_verified_review_required',
      identity_evidence: { requested_asin: job.asin, page_asin: 'B0HGLJ69MC' },
      media_identity: attachable,
    });

    expect(result.canAttach).toBe(true);
    expect(result.message).toMatch(/ASIN B0HGLJ69MC differs/);
    expect(result.message).toMatch(/Title evidence only/);
  });

  it('does not offer attachment when stored candidate provenance is inconsistent', () => {
    const result = vineRecoveryCandidateIdentity(job, {
      identity_state: 'asin_verified',
      identity_evidence: { requested_asin: 'B000000001', page_asin: 'B000000001' },
      media_identity: { available: true, attachable_for_review: false },
    });

    expect(result.canAttach).toBe(false);
    expect(result.message).toMatch(/does not match this recovery request/i);
  });

  it('does not present missing identity as an ASIN-verified candidate', () => {
    const result = vineRecoveryCandidateIdentity(job, {
      media_identity: { available: true, attachable_for_review: false },
    });

    expect(result.canAttach).toBe(false);
    expect(result.message).toMatch(/identity evidence/i);
  });

  it('keeps a legacy candidate actionable only when its stored ASIN matches the request', () => {
    const result = vineRecoveryCandidateIdentity(job, {
      media_identity: {
        available: true,
        attachable_for_review: true,
        matches_requested_asin: true,
        identity_state: 'asin_verified_variant_unverified',
      },
    });

    expect(result.canAttach).toBe(true);
    expect(result.message).toMatch(/page-ASIN evidence/i);
    expect(result.message).toMatch(/rights remain unverified/i);
  });
});
