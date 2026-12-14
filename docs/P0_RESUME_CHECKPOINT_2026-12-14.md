# PosterPro P0 Resume Checkpoint

Updated: 2026-12-14 UTC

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
