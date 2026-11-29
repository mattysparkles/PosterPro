# Release build and activation

`build_release.sh` accepts only a clean canonical `main` checkout, serializes builds, compiles/tests the backend, builds the frontend, and produces an immutable source/frontend/test manifest bundle under `/opt/apps/posterpro/releases/` (override with `POSTERPRO_RELEASE_ROOT`). It does not install dependencies. Set `POSTERPRO_PYTHON` and `POSTERPRO_PYTEST` to a reviewed environment.

For frontend and browser-extension-only changes, `build_frontend_release.sh` runs the frontend test suite, builds the Next standalone runtime, and runs the extension pairing bridge test when that source changed. It reuses the active immutable release's backend virtual environment and backend/bridge test evidence only after checking that backend and bridge sources, migrations, Python and Node lockfiles, and Node runtime declaration are byte-identical. The release manifest records which tests were run and which were reused, plus the source hashes and original evidence hash. Any backend, bridge, migration, or runtime-lock change is rejected from this fast path and must use the full runtime builder. Test/build output is kept in the release artifact, not the canonical checkout.

The first clean GitHub-lineage release may use `source-lineage-baseline.json` only when `verify_lineage_transition.py` proves that the active release source and the public GitHub base have identical production application source fingerprints. The activation guard repeats that proof against the exact active release and candidate. This transition does not rewrite or force-push public history. The old local source checkout is retained as an archive; `/opt/apps/posterpro/canonical` on `main` and GitHub `main` are the active source line.

`activate_release.sh` acquires a deployment lock, checks the release manifest and parsed UTC build time (ISO 8601 or compact UTC), atomically switches a configured active symlink, restarts explicitly configured services, retries bounded health checks through startup, and rolls the symlink back on restart/health failure. It refuses manifests requiring approval. Physical printing is recorded disabled by the build script.

The full `build_runtime_release.sh` remains the required path for backend, worker, bridge, or migration changes and emits a candidate that must pass the runtime and migration release gates. The frontend fast path emits a production release only for compatible UI/extension-only changes based on the currently active, checksummed immutable release. Activation verifies the candidate's checksums, chronology, source ancestry or the one-time verified lineage transition, serialized lock, and bounded public health checks; failed health restores the previous symlink and restarts the configured service set on that release.

For backend/application-worker-only changes, `build_backend_runtime_release.sh`
runs the full backend and bridge test suites against the exact clean `main`
commit and packages that source with the active immutable frontend artifact.
It refuses frontend, bridge, extension, printer-agent, migration, or dependency
lock changes. The frontend artifact is reused only from the checksum-verified
active release, with unchanged frontend source and lock inputs. The Python
environment is copied and its console-script shebangs are rebased into the new
release so activation does not depend on an older release directory. This path
still emits a runtime candidate; normal migration, promotion, deployment-lock,
health, and rollback checks remain mandatory.

When only release tooling changes and a prior immutable candidate has passing
backend/bridge evidence, the builder may reuse it by setting
`POSTERPRO_REUSE_TEST_EVIDENCE_FROM` to that candidate directory. Reuse is
accepted only when the checksum-verified backend/bridge source fingerprint,
Python and Node lock hashes, and runtime versions all match. The manifest
records the evidence commit and output checksum; it does not report reused
tests as newly run.

Set `POSTERPRO_SKIP_RELEASE_RETENTION=true` for an activation when existing
release artifacts must be preserved for a specific rollback or investigation.
The normal policy remains enabled by default; skipping retention does not alter
the active/rollback link or remove any release.

## Retention and source snapshots

- A successful activation runs `prune_releases.py --apply`; the daily `posterpro-release-retention.timer` repeats the same guarded policy. A dated effective-after marker is required. Artifacts predating that marker remain untouched pending explicit review, so installing the safeguard cannot silently broaden an already approved cleanup. For artifacts created after the marker, keep the active release and the three newest eligible production releases, the two newest candidates for their first day, and never remove unknown/malformed artifacts, symlink-referenced releases, or a release still used by a process. Candidates older than seven days are eligible for removal. A dry run is the default; use `--apply` only from the retention service or an explicitly reviewed operator run.
- `snapshot_canonical_source.py` creates a gzip-compressed `git archive` from a clean canonical `main` commit into `/mnt/posterprodata/backups/posterpro-source-snapshots`. It refuses dirty or unidentified source and any destination that overlaps the checkout, release store, or persistent application data. It does not copy directories recursively, so an output archive can never include itself or a nested snapshot tree. Existing dirty-source preservation archives remain separate and must not be overwritten.
- Release artifacts are never recursively included in source snapshots. Database dumps, uploaded media, credentials, browser profiles, and dirty-source preservation remain outside these source snapshots and have their own backup procedures.

Canonical development checkout: `/opt/apps/posterpro/canonical`, branch `main`, tracking `https://github.com/mattysparkles/PosterPro.git`. The previous `/opt/apps/posterpro/integration-20261110` checkout is retained as an archival reference and must not be used for builds or future feature work.
