export function vineRecoveryCandidateIdentity(job, candidate) {
  const evidence = candidate?.identity_evidence || {};
  const identity = candidate?.media_identity || {};
  const requestedAsin = String(evidence.requested_asin || identity.requested_asin || job?.asin || '').toUpperCase();
  const pageAsin = String(evidence.page_asin || evidence.gallery_source_evidence?.page_asin || identity.page_asin || '').toUpperCase();
  const targetAsin = String(job?.asin || '').toUpperCase();
  const identityState = String(candidate?.identity_state || identity.identity_state || evidence.identity_state || 'identity_unverified');

  if (!identity.available || !identity.attachable_for_review) {
    return {
      canAttach: false,
      message: 'Candidate media or its identity evidence does not match this recovery request. Keep it out of the listing and reject it or leave it for manual review.',
      tone: 'warning',
    };
  }

  if (requestedAsin && requestedAsin !== targetAsin) {
    return {
      canAttach: false,
      message: `Candidate was collected for ASIN ${requestedAsin}, not ${targetAsin}.`,
      tone: 'warning',
    };
  }

  if (pageAsin && pageAsin !== targetAsin) {
    return {
      canAttach: identityState.toLowerCase().includes('title'),
      message: `Product page ASIN ${pageAsin} differs from ${targetAsin}. Title evidence only; verify exact model and variation before adding this reference. Rights remain unverified.`,
      tone: 'warning',
    };
  }

  if (pageAsin === targetAsin) {
    return {
      canAttach: true,
      message: `Product page ASIN ${targetAsin} matched. Variation and image rights remain unverified.`,
      tone: 'neutral',
    };
  }

  if (identityState.toLowerCase().includes('title')) {
    return {
      canAttach: true,
      message: 'Title/model evidence only; the product page ASIN was not confirmed. Verify the exact product and variation. Rights remain unverified.',
      tone: 'warning',
    };
  }

  if (identity.matches_requested_asin && identityState.toLowerCase().includes('asin')) {
    return {
      canAttach: true,
      message: `Stored candidate ASIN matches ${targetAsin}, but this recovery record has no page-ASIN evidence. Verify the exact product and variation. Rights remain unverified.`,
      tone: 'warning',
    };
  }

  return {
    canAttach: false,
    message: 'Product page identity is unverified. Do not add this image until its exact product identity is established.',
    tone: 'warning',
  };
}
