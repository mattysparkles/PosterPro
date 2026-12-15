# PosterPro P0 Resume Checkpoint

Updated: 2026-12-14 UTC

> **Current continuation note (2026-12-15):** Owner confirmed all Vine items classified Archived were intentionally removed from sale. Preserve all 662; do not reactivate, review, or publish them. Processing/readiness fixes are committed as `e8d705bab4fabf8f6db6b5903148a7cb7d3e6d2a` and production deployed as release `posterpro-20261215T122432Z-e8d705bab4fa`. The production-backed Listings route classified active Vine inventory as 411 Ready for Approval, 137 Needs Attention, and 0 Processing. All 662 archive-classifier records remain excluded. See the latest continuation section in `P0_VINE_REVENUE_REMEDIATION_LEDGER.md` for root causes, approval guard, corrected image audit, and eBay evidence. Build, regression, migration-ledger, release preflight, activation, and public health gates passed. Authenticated card-level browser verification and live marketplace publication remain outstanding.

## Resume here

Repository: `/opt/apps/posterpro/canonical`, branch `main`, starting commit `8de91ef64cad66dcada3cbd1331f8e134bb1e05a`.

The workspace has uncommitted work. Preserve it. Do not reset, clean, stash, build, or deploy until the changes and untracked content have been reviewed. In particular, an untracked `data/` directory appeared; its ownership/content has not been inspected. Detailed production findings and work notes are in [P0_VINE_REVENUE_REMEDIATION_LEDGER.md](P0_VINE_REVENUE_REMEDIATION_LEDGER.md).

## Completed before pause

- Read-only production audit found 1,442 Vine listings, 20 with no image association. Two can reuse exact linked local assets; 18 have no local asset and require authorized sourcing or operator intervention. Corrected path recognition found no missing local media files among recognized stored references.
- Production approval queue returned zero because human review was conflated with publication readiness. Current edits separate those concepts and keep incomplete records discoverable with blockers; price evidence remains a publication gate.
- Added bounded selected-item image recovery, local-first asset reuse and duplicate-safe association behavior; fixed remote HTTPS URLs being mishandled as local paths; approval no longer auto-publishes.
- Upgraded frontend dependencies to Next.js 15.5.29 and compatible lint/dependency fixes. `npm audit`: zero vulnerabilities.
- Focused canonical readiness tests: 73 passed. Frontend Vitest: 67 passed. Frontend production build passed. Browser bridge suite: 22 passed.

## Not complete

- An earlier full backend test run had 1,196 passed, 3 skipped, 13 failed before subsequent fixes. Rerun the full suite.
- Browser-extension test result was not captured (the process is no longer running).
- No staging seeded browser acceptance, commit, push, CI check, new staging release, activation, production migration, or production deployment has happened.
- Expanded mandate still requires tracing/repairing eBay publishing, Google Photos Timeline, and actual Facebook/Mercari taxonomy-to-form adapters, then appropriate staging/browser validation. Live publication needs explicit item-level/batch approval and provider readback.

## Safe next actions

1. Inspect `git status`, `git diff`, and the untracked `data/` directory carefully; preserve every unique change and verify whether `data/` is user/runtime data.
2. Rerun focused Vine/image/approval tests and the full backend suite; run frontend, browser bridge, and browser-extension tests.
3. Continue the actual integration trace and staging browser acceptance. Staging is the existing database/services (`posterpro_staging`, backend `127.0.0.1:8130`, frontend `127.0.0.1:3131`); do not create another staging environment or change its configuration.
4. Only after review and required gates: commit to canonical `main`, push and inspect hosted CI, build/activate an immutable staging release, validate, then evaluate production release against the documented lock, backup, migration, rollback, health, and verification gates.

Production data has remained read-only. No listings have been published by this work.

## Resume update — after power interruption

Updated after resuming on 2026-12-14.

- Full backend suite completed successfully: **1,211 passed, 3 skipped** in 465.55 seconds (warnings only).
- Frontend Vitest: **21 files / 67 tests passed**; frontend production build passed on Next.js **15.5.29**; `npm audit` reported **0 vulnerabilities**.
- Browser extension: **214 passed, 0 failed**. Browser bridge: **22 passed**. Mercari preparation/adapter focused tests: **4 passed**. `git diff --check` and backend `compileall` passed.
- Current tree remains dirty on `main`, starting HEAD `8de91ef64cad66dcada3cbd1331f8e134bb1e05a`; nothing was committed, pushed, released, migrated, or deployed. No production listing or marketplace state was changed.
- New outstanding source changes include `marketplace_field_mapper.py`, Mercari editor changes, and Mercari/preflight/extension transport tests. The Mercari flow now routes the saved taxonomy reference/path into manual listing preparation while clearly keeping it unverified and blocking false claims of native category IDs/live publication. The supported automation path remains manual/operator-controlled because Mercari's policy prohibits unauthorized automated extraction or listing automation.
- Facebook taxonomy collection in production has only 30 seller-form nodes and zero verified leaves; the existing paired extension authorization is expired. Facebook's separate Meta product catalog tree must not be presented as seller Marketplace taxonomy. A fresh operator paired browser session is the external dependency to finish supported live form observations.
- Staging exists and is healthy, but its DB is missing source taxonomy tables and its migration ledger contains only baseline plus five entries. Do not apply the remaining source SQL files indiscriminately. No candidate staging release or browser acceptance was performed.
- `git diff --check` and compileall succeeded. The first compile attempt used a nonexistent canonical venv path; rerun succeeded with `/opt/apps/posterpro/repo/backend/.venv/bin/python`.

### Next exact actions

1. Continue source review; preserve untracked `data/` (empty runtime-shaped JSON files/assets directory were noted in the prior ledger; inspect ownership before any disposition).
2. Resolve the migration/staging source mismatch and implement supported hierarchy UX only against clearly labeled references; do not fabricate live taxonomy evidence.
3. Run actual staging browser acceptance on a versioned candidate after source/test review; staging service unit paths need an explicit staging-only activation/rollback procedure.
4. Commit coherent source on canonical `main`, push via established repository process, verify GitHub Actions, then build and activate staging only after gates pass.
5. Production remains read-only until release gates pass. Live marketplace acceptance still needs a specific operator-approved listing and provider readback; no real listing was published.

## Production execution update — 2026-12-14

- Canonical commits pushed: `a843110` (Vine review/image recovery) and `abcd235` (ignore local runtime stores). The four tiny root `data/*.json` files contain empty stores; retained in place and excluded with `/data/` so source release checks can remain clean.
- Built and promoted a production release artifact from `abcd235`: candidate `posterpro-20261214T174236Z-abcd2352fe38`; promoted artifact `posterpro-20261214T175946Z-abcd2352fe38`. Backend 1,211 passed / 3 skipped, bridge 22 passed, Next 15.5.29 build and runtime preflight passed. This artifact is **not activated** and is superseded by an explicit-retry code correction now in progress; preserve both artifacts.
- Verified production is `posterpro` / role `postgres`, read-only for audit. Production previously had 1,442 Vine listings, 20 with no associated usable local image; 2 exact linked assets are locally reusable and 18 have no exact local asset. No production listing/image/price/approval/publication records were changed.
- Current production release before activation: `posterpro-20261213T111929Z-ebf6c60d4734`, Next.js 14.2.20. Staging remains on its prior 8de91 release. Specialized production Vine/publish/dispatcher/inventory/preflight/beat workers are active; the generic `posterpro-worker` is disabled but is not the service handling these queues.
- Production database originally lacked only `20261213_pricing_research_sessions.sql` from the candidate allowlist. Before mutation, created `/mnt/posterprodata/backups/postgres/posterpro-20261214-pre-migration-abcd235.dump` (192,770,902 bytes) and verified its table of contents and full stream decompression. Applied only that additive, checksum-tracked migration; it creates pricing research tables/indexes/foreign key and does not update listing prices. Production migration ledger now matches the candidate plan, fingerprint `c3987afd005a1fb4acfda4601f9176fbb8492d54ef84e6c872f41fa5623f303a`.
- Read-only import reconciliation of 7,499 unlinked Vine rows: 7,361 exact order-number + ASIN + date + product-name matches to linked rows; 26 order-number matches with identity conflicts; 112 with no linked order-number match (138 requiring exact identity review total). 63 rows are cancelled. No listings were created or rows relinked.
- Read-only eBay audit: 39 durable October jobs are still `operator_approved_live_queue`; none were triggered. Do not replay this stale batch without current item-level confirmation. Provider history includes actual invalid category/condition/package-weight errors, offer 25713 “This Offer is not available,” 500/25001, and OAuth-classified errors. Current code contains exact-SKU reconciliation and 25713 handling; no provider write was made.
- Production worker journal shows the latest Vine sweep found 723 listings with usable media, 8 existing terminal jobs and zero pending jobs. The selected retry path could report terminal jobs as already present without reopening them at the attempt cap. Fix in progress adds explicit-only operator retry with retained attempt history; scheduled sweeps will not recycle permanent review states.
- Hosted GitHub Actions run 427 for `a843110` was canceled after a second push; the backend job was manually rerun and is still in progress. The next code commit will create the final required run. Production activation is held until required checks complete.
- Backup, migration, promotion, and release candidate creation are complete, but the active production symlink has not changed. The superseded release artifact will not be activated.

### Next exact actions

1. Finish the explicit-only Vine retry change, its focused regression tests, and compile checks; update UI result counts.
2. Commit and push the retry fix. Run the full backend, frontend, browser extension, and bridge gates on that exact commit and confirm hosted CI.
3. Build and promote a new immutable candidate against the already-migrated production schema. Keep existing candidates and rollback release.
4. Activate only through `activate_release.sh` under `/run/lock/posterpro-deploy.lock`, use `/opt/apps/posterpro/current`, skip retention pruning, restart the coordinated app/worker set, and verify health/route/media/queue behavior. Roll back through the script if health fails.
5. Do not trigger the 39 old eBay jobs. A live eBay publication still requires a fresh explicit item/batch approval. Facebook collection requires a fresh paired operator browser authorization; Mercari remains manual/operator-controlled under marketplace policy.

## Production activation and live verification — 2026-12-15

- The exact-commit build was interrupted after the backend suite by a laptop shutdown. Its candidate was resumed, not rebuilt: backend `1,212 passed, 3 skipped`; bridge `22 passed`; Next.js `15.5.29` production build and CSS checks passed; runtime preflight passed with 407 API routes imported. GitHub Actions CI run 429 for `6b8a1da` completed successfully.
- Promoted immutable release `posterpro-20261215T065454Z-6b8a1dac6c95`, then activated through `ops/release/activate_release.sh` under the deployment lock with retention pruning disabled. The previous `ebf6c60` release remains intact for rollback. No destructive migration ran during activation; the candidate matched the already-applied five-migration production ledger (`c3987afd...303a`).
- Production now runs commit `6b8a1dac6c95f931e84130dfa04982ab8475c24c`; active symlink points to the promoted release. All nine coordinated backend/frontend/worker/bridge services report active. Public `/api/health` reports `ok=true` and `database_ready=true`; `/listings` returns HTTP 200. `/frontend-deployment` confirms the exact active SHA, Next build ID `LGJvp3HCqNyMT3k-UrWJ0`, and immutable release path.
- Read-only production inventory verification (operator user 2): 1,442 Vine listings; lifecycle classifier distribution is `processing=527`, `needs_attention=21`, `review=0`, `ready=0`, `published=192`, `archived=662`, `sold=27`, `policy_blocked=7`, `provider_retry=6`. These buckets sum to 1,442. Stored status strings remain `PROCESSED=1,096`, `posted=159`, `archived=62`, `ready=62`, `draft=63`; classification uses the canonical deployed readiness service and is distinct from stored status.
- Follow-up on the zero human-review count: all 538 persisted `needs_review=true` Vine flags are stale lifecycle markers on non-review records. They classify as archived (484), published (41), or sold (13); none is an active unapproved listing. The zero Ready/Review counts therefore reflect no currently qualifying active drafts, not the earlier query hiding eligible active review items. Current live work remains visible in Processing and Needs Attention.
- Read-only Vine media verification: 1,422 listings have image associations with existing local bytes; 20 have no usable image association. Of those 20, two have exact import-linked local assets available for explicit recovery and 18 have no linked local asset. Recovery table has 129 `review_required`, 8 `manual_review_required`, and zero pending jobs; five manual-review jobs are bound to image-missing listings. No repair job was enqueued and no image association was changed. A real local Vine asset served through `/media/thumbnail` with HTTP 200. 1,029 older `storage/...` references point to existing files and are normalized by the deployed frontend helper before serving.
- Production `/api/listings?...` returned 401 without an authenticated operator session, so no claim is made that an authenticated browser session rendered these counts. The actual active `/listings` route and deployment identity were checked over the public application; the classifier counts above were computed read-only using the same deployed route classifier against production rows.
- eBay: the 39 stale October publish jobs remain untouched; no marketplace write or publication was triggered. Live publication remains dependent on fresh item-level operator approval and resolution of provider/account errors already recorded in the ledger. Facebook collector still needs a fresh paired browser authorization; Mercari remains an operator-controlled form workflow. Google Photos Timeline publication still needs an authorized real item and provider-confirmed publish/readback.
- Remaining Vine image actions: operator selects the two exact-asset items for local recovery; 18 missing-image items require authorized source availability or targeted operator action. The owner’s next Vine spreadsheet can be imported with per-row processing outcomes; the production file has not yet been supplied or imported.
