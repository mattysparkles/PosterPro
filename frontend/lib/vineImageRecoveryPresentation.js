export function vineRecoveryCandidateIdentity(job, candidate) {
  const evidence = candidate?.identity_evidence || {};
  const identity = candidate?.media_identity || {};
  const requestedAsin = String(evidence.requested_asin || evidence.listing_asin || evidence.asin || identity.requested_asin || job?.asin || '').toUpperCase();
  const pageAsin = String(
    evidence.page_asin
      || evidence.gallery_source_evidence?.page_asin
      || evidence.source_page_asin
      || evidence.source_asin
      || identity.page_asin
      || '',
  ).toUpperCase();
  const targetAsin = String(job?.asin || '').toUpperCase();
  const identityState = String(candidate?.identity_state || identity.identity_state || evidence.identity_state || 'identity_unverified');
  const identityClass = !pageAsin ? 'insufficient_page_identity' : pageAsin === targetAsin ? 'exact_page_asin' : 'different_page_asin_review';

  if (!identity.available || !identity.attachable_for_review) {
    return {
      canAttach: false,
      identityClass,
      pageAsin: pageAsin || null,
      message: identity.file_available === false
        ? 'Candidate file is missing or outside PosterPro media storage. Keep it out of the listing.'
        : 'Candidate media or its identity evidence does not match this recovery request. Keep it out of the listing and reject it or leave it for manual review.',
      tone: 'warning',
    };
  }

  if (requestedAsin && requestedAsin !== targetAsin) {
    return {
      canAttach: false,
      identityClass,
      pageAsin: pageAsin || null,
      message: `Candidate was collected for ASIN ${requestedAsin}, not ${targetAsin}.`,
      tone: 'warning',
    };
  }

  if (pageAsin && pageAsin !== targetAsin) {
    return {
      canAttach: identityState.toLowerCase().includes('title'),
      identityClass,
      pageAsin,
      message: `Product page ASIN ${pageAsin} differs from ${targetAsin}. Title evidence only; verify exact model and variation before adding this reference. Rights remain unverified.`,
      tone: 'warning',
    };
  }

  if (pageAsin === targetAsin) {
    return {
      canAttach: true,
      identityClass,
      pageAsin,
      message: `Product page ASIN ${targetAsin} matched. Variation and image rights remain unverified.`,
      tone: 'neutral',
    };
  }

  if (identityState.toLowerCase().includes('title')) {
    return {
      canAttach: true,
      identityClass,
      pageAsin: null,
      message: 'Title/model evidence only; the product page ASIN was not confirmed. Verify the exact product and variation. Rights remain unverified.',
      tone: 'warning',
    };
  }

  if (identity.matches_requested_asin && identityState.toLowerCase().includes('asin')) {
    return {
      canAttach: true,
      identityClass,
      pageAsin: null,
      message: `Stored candidate ASIN matches ${targetAsin}, but this recovery record has no page-ASIN evidence. Verify the exact product and variation. Rights remain unverified.`,
      tone: 'warning',
    };
  }

  return {
    canAttach: false,
    identityClass,
    pageAsin: null,
    message: 'Product page identity is unverified. Do not add this image until its exact product identity is established.',
    tone: 'warning',
  };
}
