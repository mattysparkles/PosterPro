# P0 Vine and Revenue Recovery Ledger

Updated: 2026-12-14 UTC

## Scope and safety

- Canonical branch: `main`; starting commit: `8de91ef64cad66dcada3cbd1331f8e134bb1e05a`.
- Production is read-only during diagnosis; no production listing, price, image, marketplace, or schema data has been modified.
- Production release activation is authorized by the operator, but no listing may be published without item-level or batch-level approval. Approval alone must never publish.
- Staging is the existing `posterpro_staging` database and services on 8130/3131.

## Confirmed Vine and approval findings

- Production contains 1,442 Amazon Vine listing records. Of these, 1,422 have at least one valid local image association; 20 have no image association.
- Of the 20, two have exact linked local media asset IDs and are recoverable without an external request. Eighteen have no local asset; their ASIN is present, but any new source retrieval remains subject to authorization and source availability.
- Earlier audit code falsely counted 86 local images as broken because it did not recognize absolute storage paths. A corrected storage-root audit found 32,190 `/media/...` and 2,058 absolute local references and no missing local files among them.
- Production Vine status distribution: draft 63, ready 62, posted 159, `PROCESSED` 1,096, archived 62. Processing state: blocked 13, complete 698, needs_attention 681, queued 4, retry 17, unpublishing 29.
- `GET /listings?source_type=amazon_vine&queue=review` returned zero because lifecycle classification required current publication readiness. Human review and marketplace publishability were conflated. The API and actual Listings route use the same canonical classifier; the inactive legacy drawer was not the production route.
- Pricing evidence remains a publication gate. Missing evidence does not create a price; such items can still be reviewable with a visible blocker.
- Vine import currently creates recovery jobs only for a subset of unlinked imports. Production recovery jobs were all terminal review states (137 total), with zero pending; enqueue/backfill coverage did not include every image-less listing.
- Production Vine import rows: 16,413; 8,914 linked import rows (1,439 distinct listing IDs), 7,499 without listing links; zero dangling linked listing IDs.

## Fixes in progress

- Separate Vine human-review classification from marketplace publication readiness.
- Include image-, price-, category-, and specifics-blocked Vine products in the actionable review workflow without changing publication gates.
- Enforce explicit publishing action after approval regardless of legacy auto-publish preference.
- Reuse linked local media before source discovery; validate configured-storage references; deduplicate associations; restore a primary when absent while preserving operator-selected primary media.
- Add bounded selected-item recovery controls (maximum 25) and surface local reuse/job counts.
- Fix remote HTTPS image URLs being misclassified as relative local file paths.
- Upgrade Next.js to maintained patched 15.5.29 and update the dependency tree; current `npm audit` reports zero vulnerabilities after compatible PostCSS and brace-expansion overrides and ESLint 9 upgrade.

## Validation status

- Targeted backend tests: 7 passed for image recovery, queue semantics, approval behavior, and canonical readiness.
- Frontend Vitest: 21 files, 67 tests passed.
- Browser-extension test command started; completion count not yet captured.
- Full backend suite, bridge/browser suite, staging seeded UI acceptance, release build, hosted CI, deployment, and production verification remain outstanding.
- No commit, push, release candidate, or activation has occurred.

## Remaining release blockers

- Complete automated test gates and staging UI/browser acceptance.
- Verify retry endpoint coverage and durable image recovery semantics, including exact identity and storage rights.
- Build and activate a versioned staging candidate using the existing release process; preserve shared media roots and active worker queues.
- Verify GitHub Actions after pushing the canonical commit.
- Production deployment can proceed only after compatible build, migration preflight, rollback verification, staging acceptance, and deployment lock/stale-release checks.
- Live eBay, Google Photos, Facebook, and Mercari publication acceptance requires operator-authorized item(s) and real provider readback; no mock result counts as success.

## Expanded recovery mandate and pause checkpoint — 2026-12-14

- Operator expanded the scope from Vine recovery to end-to-end inventory-to-publication, prioritizing current Vine intake/approval, eBay, Google Photos Timeline, then Facebook Marketplace and Mercari. Facebook/Mercari full supported taxonomy selection and publishing-form integration are immediate deliverables. Publishing still requires explicit item/batch approval; paid AI, price changes, destructive migrations, and overwrite of operator-approved work remain prohibited absent approval.
- Working tree is intentionally dirty and must be preserved. In addition to the files listed below, an untracked `data/` directory appeared and has not been inspected or modified. Do not clean/reset/stash or build from this tree before reviewing all unique changes and data ownership.
- Latest validation: `backend/tests/test_canonical_readiness.py` 73 passed after queue-order fixes; previous full backend run was 1,196 passed, 3 skipped, 13 failed on an earlier in-progress revision, so the full suite must be rerun. Frontend Vitest: 21 files / 67 tests passed. Next 15.5.29 production build passed; `npm audit` reported 0 vulnerabilities after overrides. Browser bridge tests: 22 passed. Browser-extension test completion was not captured; process is no longer running.
- Existing staging health previously returned 200 (`posterpro_staging`, backend 8130, frontend 3131). Current staging is still the old immutable release based on the starting commit; no new candidate was built or activated. No code has been committed, pushed, deployed, or migrated.
- Source files modified: backend `routes.py`, `vine_imports.py`, `canonical_readiness.py`, `vine_image_recovery.py`, `vine_import_service.py`, `workers/tasks.py`; tests `test_canonical_readiness.py`, `test_marketplace_api.py`, `test_vine_import.py`; frontend `ListingsGridCard.js`, `lib/api.js`, `pages/listings.js`, `package.json`, `package-lock.json`. Ledger is new. Preserve and review untracked `data/` before proceeding.
- Exact next sequence: inspect `git diff` and untracked `data/` without deletion; run focused Vine/import/image/approval tests and rerun full backend suite; run frontend tests/build, bridge and extension suites; inspect actual Facebook/Mercari adapter and taxonomy paths plus eBay blockers; finish staging synthetic browser acceptance; then commit coherent changes, push, verify hosted CI, build/activate a versioned staging release, and proceed to production only after migration/rollback/deployment gates. Never claim real marketplace publication without provider readback.
- A concise recovery handoff is in `docs/P0_RESUME_CHECKPOINT_2026-12-14.md`.

## Resume update — 2026-12-14

**Validation completed:** full backend suite `1,211 passed, 3 skipped`; frontend Vitest `21 files / 67 tests passed`; Next.js 15.5.29 frontend build passed; `npm audit` 0 vulnerabilities; browser extension `214 passed`; browser bridge `22 passed`; focused Mercari tests `4 passed`; `git diff --check` and backend compileall passed.

**Taxonomy integration state:** Mercari reference category path now reaches the manual listing preparation packet with its source/version namespace retained. It remains unverified against a current live Mercari form; no external category ID is treated as a native marketplace ID. Facebook seller-form taxonomy evidence remains partial (30 nodes, zero verified leaves) and the paired extension authorization is expired. Meta product catalog taxonomy is a distinct reference and cannot substitute for Marketplace seller-form categories. No crawler or unauthorized marketplace automation is used.

**Release state:** branch `main`, HEAD still `8de91ef64cad66dcada3cbd1331f8e134bb1e05a`, dirty working tree preserved. No commit, push, release build, activation, migration, or deployment. Staging DB has only baseline plus five recorded migrations and lacks source taxonomy tables; migration review is required before staging acceptance. Production remained read-only; no marketplace listing was published.

**Next:** review full diffs and preserve `data/`; resolve staging migration compatibility and implement supported hierarchical reference selection; stage a reviewed immutable candidate and perform UI/browser acceptance; commit/push and verify hosted CI; then evaluate production gates and live provider acceptance with explicit item approval.

## Production execution update — 2026-12-14

Production release remains the Dec 13 artifact until activation. Commits `a843110` and `abcd235` are pushed to `main`. Production candidate `posterpro-20261214T175946Z-abcd2352fe38` passed full local release gates but is held and superseded by an explicit-retry correction; it has not been activated. Production data changes: one additive, checksum-tracked pricing schema migration applied only after a verified 192,770,902-byte pg_dump backup. No prices, listing rows, images, approvals, jobs, or publication state were edited.

Read-only production Vine import-row reconciliation: 7,361 of 7,499 unlinked rows exactly match linked order number + ASIN + date + product name; 26 order-number matches conflict on product identity; 112 have no linked order-number match (138 exact-identity review cases total); 63 cancelled rows. No automatic relinking/creation was performed. eBay history shows 39 October operator-approved live-queue jobs, left untouched; actual errors include invalid category/condition/weight, `25713` unavailable offer, provider `25001`, and OAuth-classified failures. Current existing code has exact-SKU reconciliation and exact 25713 handling.

Production services before deployment are healthy (`/health` and `/listings` return 200), but current frontend remains Next 14.2.20. Specialized workers are active. The latest Vine worker sweep reports 723 usable-media listings, 8 terminal recovery jobs, and zero pending. New finding: the bounded selected retry did not reopen capped terminal jobs. A correction is underway to allow a fresh bounded attempt only after explicit operator selection while preserving previous attempts/candidates; scheduled scans do not reopen permanent review cases.

Latest full backend/bridge evidence is for commit `abcd235`: 1,211 passed, 3 skipped; bridge 22 passed; Next 15.5.29 build and runtime preflight passed. Frontend Vitest 67, extension 214, bridge 22, audit 0 findings passed before this retry-only patch. GitHub run 427 for `a843110` was canceled by a subsequent push and its rerun remains in progress; final code needs its own hosted CI result. No production activation yet.

## Production activation and verified state — 2026-12-15

### Release and service verification

- Activated immutable release `posterpro-20261215T065454Z-6b8a1dac6c95` from canonical commit `6b8a1dac6c95f931e84130dfa04982ab8475c24c` using the documented activation script and deployment lock. Release retention was explicitly skipped; all older artifacts and the prior rollback release remain preserved.
- Exact-release validation: backend `1,212 passed, 3 skipped`; bridge `22 passed`; Next.js `15.5.29` build/CSS gate passed; runtime preflight passed with 407 backend routes, backend/dispatcher worker imports, isolated bridge health, exact five-migration production schema fingerprint `c3987afd005a1fb4acfda4601f9176fbb8492d54ef84e6c872f41fa5623f303a`. Hosted GitHub Actions run 429 concluded success.
- All nine coordinated production service units are active. Public `/api/health` reports database ready; `/listings` returns 200. `/frontend-deployment` reports the deployed commit, build ID `LGJvp3HCqNyMT3k-UrWJ0`, and exact active release path. A real local Vine image thumbnail served with HTTP 200.
- No inventory, price, listing image, approval, marketplace, or recovery-job rows were changed in this deployment. No live marketplace publish was attempted.

### Post-activation production audit (read-only)

| Vine lifecycle bucket | Listings |
| --- | ---: |
| Processing | 527 |
| Needs Attention | 21 |
| Ready for human approval | 0 |
| Ready after explicit approval | 0 |
| Published | 192 |
| Archived | 662 |
| Sold | 27 |
| Policy blocked | 7 |
| Provider retry | 6 |
| **Total** | **1,442** |

Stored status counts remain `PROCESSED=1,096`, `posted=159`, `archived=62`, `ready=62`, `draft=63`. These differ from the lifecycle buckets because status strings alone do not define readiness. The classifier is the same deployed Python classifier used by the Listings route. The dashboard API itself returned 401 without an authenticated operator session; the public `/listings` route and deployment identity returned 200, but an authenticated browser session was not available for interactive card verification. Thus the verified live Ready count remains zero. The deployed logic keeps unresolved data in Processing/Needs Attention rather than falsely declaring it publish-ready; no inventory was promoted merely to make the Ready count nonzero.

The 538 Vine rows carrying legacy `needs_review=true` flags were reconciled against lifecycle and identity states: 484 classify Archived, 41 Published, and 13 Sold. None is an active unapproved review candidate. This explains why the earlier empty queue was not hiding a qualifying active Vine row after the classifier repair; the previously stale flags must not revive archived, sold, or already-published inventory.

### Image and queue facts

- 1,422/1,442 Vine listings have image references whose corresponding local files exist; 20 have no usable association. Two of those 20 have exact import-linked local media available for selected local recovery; the other 18 have no linked local file and require authorized source acquisition or operator intervention.
- There are 137 terminal recovery jobs (`review_required=129`, `manual_review_required=8`) and zero pending jobs. Five manual-review jobs are directly linked to image-missing listings; no retry was triggered automatically. The operator-selected retry endpoint can reopen capped terminal jobs while preserving retry history.
- 1,029 historical `storage/...` path values map to actual files below the configured storage root. The current frontend helper normalizes them to served `/media/...` URLs; sample derivative request returned 200. No stored path or image association was rewritten.
- A production `/api/listings?...` request without an authenticated session returns 401. Do not describe the live UI as interactively verified until an operator session is available; only public route status, deployment identity, and production-backed classifier counts are verified here.

### Remaining execution boundaries

- The owner’s newest Vine spreadsheet was not present, so import totals for that file are not available. The importer remains ready for supported CSV/XLSX and emits durable per-row results; live file acceptance awaits the actual supplied sheet.
- The 39 stale October eBay jobs remain untouched. No provider publish was requested or performed. A fresh approved item and successful provider reconciliation/readback are still required for live eBay acceptance.
- Facebook seller-form taxonomy still requires a fresh paired browser authorization; the earlier 30 observed nodes do not prove any verified leaves. Mercari must stay in its operator-controlled supported form workflow; spreadsheet reference categories are not treated as live marketplace IDs.
- No authorized real Timeline item was published. Google Photos to confirmed marketplace URL remains dependent on an operator-approved item and provider session.
- The deployed application release is production verified for health, route, worker set, release identity, and real media serving. Queue classification is production-data verified, but authenticated UI card rendering and live marketplace publication acceptance remain unverified for the reasons above.

### Verification continuation — 2026-12-15

- Full backend regression suite: **1,217 passed, 3 skipped** (`backend/tests`, 497 seconds; warnings are from existing test/dependency output).
- Frontend suite: **67 passed** (`frontend/npm test`).
- Browser extension suite: **214 passed** (`node --test tests/*.test.js`).
- Automation bridge suite: **22 passed** (`bridge/tests`).
- `git diff --check` passed. Ignored runtime data, local database, and storage paths were preserved; no reset, clean, stash, or data deletion was performed.
- Production verification remains read-only: active Vine route counts remain 411 Ready for Approval, 137 Needs Attention, and 0 Processing; the 711 sold/archived/closed exclusions were not acted upon. Authenticated browser card rendering is still not verified because no production operator session is available in this execution context.
- At the time of this interim note, source changes were not committed or deployed. They were later committed, pushed, passed hosted CI and release gates, and activated as recorded below.
- No eBay, Facebook, Mercari, or Timeline publication was attempted. Real eBay publication remains blocked on current provider reconciliation and a new explicit item-level operator approval. Marketplace outcome counts remain zero for this continuation.

## Owner clarification and processing recovery continuation — 2026-12-15

### Archive protection

- The owner explicitly confirmed that Vine records classified Archived were intentionally removed from sale (personal use, reserved, given away, or sold elsewhere). Preserve the 662 archived-classifier records and their historical data. Do not investigate them for reactivation, include them in review, or publish them.
- Added a reimport guard in `backend/app/services/vine_import_service.py`: an exact match to an owner-archived Vine listing remains linked for audit but is skipped by draft generation. Regression test: `test_reimported_archived_vine_listing_is_never_reactivated`.

### 527 stale Processing records

- Read-only production evidence found no active lease, future retry, or active preflight job for any of the 527 records.
- Root-cause grouping: 472 were stale image/preflight requirement markers with no worker/retry; 51 were stale or blocked marketplace-preflight state with no job; 4 were orphaned `queued`/`preflight` labels with no durable job. The old classifier's preflight shortcut and persisted blocker markers incorrectly treated these as Processing.
- Source fix requires recent durable preflight-job timestamps, a live lease, or scheduled retry before reporting Processing. Historical stage/error text and bare queued flags no longer qualify. Completed products with title, complete canonical identity/copy, and an associated non-rejected local photo can reach human review while marketplace blockers remain intact.
- Production DB identity was verified as `posterpro` / `postgres`; its session default is writable, so route verification used an explicitly READ ONLY transaction. Result for active Vine inventory: **411 review, 137 needs attention, 0 processing**. In-process GETs to `/listings?source_type=amazon_vine&queue=review`, `needs_attention`, and `processing` returned HTTP 200 with totals 411, 137, and 0. This is production-data/backend-route verification, not an authenticated browser session.
- The original 662 archived records were not included in this continuation's transition work; no inventory, prices, images, or marketplace state were modified.

### Review approval vs. publication authorization

- A blocked human approval attempt now records `human_review_approved_at/by_user_id` independently. Only a currently publishable destination receives `operator_approved_at/by_user_id`, which remains the publication authorization consumed by the existing publish flow. No publish job is created by review approval alone.
- A prior explicit publication approval/status is not cleared or demoted by a later blocked check. A human-reviewed blocked Vine record is no longer surfaced as awaiting first review and remains available through the actionable attention/draft route.
- Regression tests for review readiness, stale-job classification, approval blocked by destination requirements, and archived reimport passed (focused run: 6 passed).

### Image audit correction

- The prior checkpoint's “2 exact import-linked assets reusable” leads did not survive content validation. Fresh read-only investigation found no import-linked media IDs for the 20 total listings without associations. Five name/ASIN-correlated local assets were inspected and are Amazon Prime logo placeholders, not product photographs; they must not be attached. No media was attached or downloaded.
- Applying the owner's active-inventory boundary first: 731/1,442 Vine listings are active, unsold, and non-archived; 711 are excluded by archived/sold/closed status or archive labels. **Five active listings lack any image reference; none has a verified reusable image, so all five require authorized sourcing or operator-provided photos.** The other 15 of the prior 20 missing-image records are in the excluded inventory and were not queued or repaired.
- Among active listings, 42 image-bearing records have no persisted primary marker (the other 684 do). This is metadata evidence only; file presence does not prove the image depicts the exact model. No blanket image reapproval was performed.

### eBay evidence (read-only)

- Production operator user 2 has 72,549 persisted eBay publish attempts and 1,369 jobs with an eBay target. Recent attempt errors include `MARKETPLACE_ERROR` (55/100), `EBAY_SHIPPING_DATA_INVALID` (22), `EBAY_OAUTH_EXPIRED` (8), `EBAY_INVALID_CATEGORY` (8), and `EBAY_ITEM_SPECIFIC_MISSING` (6). Historical attempt records are from October; no retry was triggered.
- Current eBay-target job statuses: 981 failed, 237 completed, 81 canceled, 39 queued, 16 blocked, 9 submitted-pending-review, 5 partial, and 1 awaiting-operator-review. Newer blocked jobs state that eBay requires an approved seller photo or authorized catalog/manufacturer image. No provider mutation, offer creation, or publication was attempted during this continuation.
- The legacy eBay `25707` remote-inventory SKU issue and `25713` offer reconciliation remain historical blockers requiring current provider readback. Old jobs with uncertain outcomes remain untouched. Real eBay publication still requires an item-specific approval and a clean provider reconciliation/readback.

### Current source/release state

- At the time of this checkpoint, canonical source contained pending changes. These were subsequently committed as `e8d705bab4fabf8f6db6b5903148a7cb7d3e6d2a` and deployed in release `posterpro-20261215T122432Z-e8d705bab4fa` as recorded below.
- No newest Vine spreadsheet was supplied. Facebook still needs a fresh operator browser authorization to collect seller-form leaves; Mercari still needs live form confirmation; no real Timeline or marketplace publication occurred.

### Production release activated — 2026-12-15

- Canonical application commit: `e8d705bab4fabf8f6db6b5903148a7cb7d3e6d2a`, pushed to `origin/main`. Hosted GitHub Actions run 431 completed successfully.
- Production release activated: `posterpro-20261215T122432Z-e8d705bab4fa`, frontend build ID `63EU42IwHiHTPfocxwXd5`, schema version `20261213_pricing_research_sessions.sql`. Previous active release `posterpro-20261215T065454Z-6b8a1dac6c95` remains intact as rollback target. Release retention was explicitly skipped; no artifacts were deleted.
- Candidate gates passed: backend `1,217 passed, 3 skipped`; bridge `22 passed`; frontend production build and required CSS verification; frontend tests `67 passed`; extension tests `214 passed`; runtime import/preflight (407 backend routes); isolated bridge health; and checksum verification.
- Promotion matched all five candidate migration checksums against the existing production migration ledger. No production migration was run. Production activation passed the scripted public API and frontend health checks with automatic rollback available.
- After activation, all nine configured backend/frontend/worker/bridge systemd services reported active. Public `/api/health` returned `ok=true` and `database_ready=true`; `/listings` returned HTTP 200; `/frontend-deployment` reported the deployed SHA and build ID above. These are service and route checks; an authenticated browser session for human-visible card verification was unavailable.
- A redundant post-activation recount was stopped after it began consuming a CPU core. It used explicit READ ONLY transactions and made no mutations. Previously recorded production-backed queue totals remain 411 Ready for Approval, 137 Needs Attention, and 0 Processing. No prices, images, archive flags, listings, marketplace offers, or publication records were changed.

### Listings Item # sorting — 2026-12-17

- Implemented server-side numeric sorting by PosterPro listing ID (`item_number`) in `GET /listings`, so ordering is correct across pagination and queue filters. Added an Item # option to the actual Listings sort control; selecting it defaults to highest ID first, and the existing direction button switches to lowest-first. Changing sort resets pagination to page 1.
- Added API, UI-control, and backend regression coverage for numeric ascending/descending order across pages and the Ready for Approval queue.
- Source commit `215d27797cfb0720d049975ee2a19a4eeae2e3e3` is pushed to `origin/main`. Hosted GitHub Actions `validate` completed successfully. Frontend suite: 69 passed; focused backend Listings file: 16 passed; Item # UI/API tests passed; Next.js 15.5.29 production build and required CSS verification passed.
- The full immutable runtime candidate gate reported `1,217 passed, 3 skipped, 1 failed`. The single failure was `test_repair_vine_listing_images_replaces_unsafe_sources_with_amazon_cache`, where the full run observed a UUID-named persisted local image instead of the fixture's expected original filename. The test passed in isolated reruns. This unrelated inconsistent result remains unexplained, so the candidate was not promoted or activated. Candidate evidence is preserved at `/opt/apps/posterpro/releases/posterpro-20261217T223053Z-215d27797cfb`; production remains on `posterpro-20261215T122432Z-e8d705bab4fa`. No migration or production data change was made.

### Listings review queue rendering and extension pairing — 2026-12-18

- Owner retried browser extension pairing after reloading and restoring internet connectivity; pairing succeeded. Production logs had already shown heartbeats and extension jobs being claimed, so no pairing code or extension state was changed.
- Investigated the report that Vine Ready for Approval showed no listings. Production-backed dashboard readiness counted 411 human-review listings; the Listings API's own Vine review classifier returned 406. The Listings page then filtered API-returned cards again, preferring `canonical_readiness.queue` over the server's `queue_bucket`. That incorrectly treated publication blockers as disqualifying human review and could hide rows already selected by the review endpoint.
- Changed `frontend/pages/listings.js` to use the server-selected queue bucket first, falling back to canonical readiness only for older responses without `queue_bucket`. Added `frontend/lib/listing-queue.js` and regression coverage for a review row whose publication readiness is attention.
- Frontend suite: 73 passed. Frontend-only immutable release build passed Next.js 15.5.29, CSS verification, runtime preflight, and bridge health smoke. Hosted GitHub Actions run 436 passed backend/worker, bridge, frontend, extension category, production build, and CSS gates.
- Source commit `438b08a82e203f03c0858f8def99f12bc75ee32a` was pushed and deployed as `posterpro-20261218T070236Z-438b08a82e20`. Activation preserved all existing releases and skipped retention cleanup. Production health returned `ok=true`, `database_ready=true`; `/listings` returned HTTP 200; `/frontend-deployment` identified the new SHA; backend, frontend, Vine worker, publish worker, and automation bridge services are active.
- No inventory, approval, price, image, archive, marketplace, or publication data was changed. Authenticated browser card-level verification remains outstanding because this execution has no operator browser session. After refreshing Listings, verify the Ready for Approval tab and Amazon Vine source filter; if it is still empty, capture the selected tab/source filters and the visible count for targeted follow-up.
