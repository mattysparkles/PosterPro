#!/usr/bin/env bash
set -euo pipefail

# Backend/worker-only fast path. It reruns the full backend and bridge suites
# against exact-commit source while reusing the active release's frontend
# artifact only when every frontend input is unchanged.
repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"
release_root="${POSTERPRO_RELEASE_ROOT:-/opt/apps/posterpro/releases}"
active_link="${POSTERPRO_ACTIVE_RELEASE_LINK:-/opt/apps/posterpro/current}"
lock_path="${POSTERPRO_RELEASE_LOCK:-/run/lock/posterpro-release-build.lock}"
python_runner="${POSTERPRO_PYTHON:-/opt/apps/posterpro/repo/backend/.venv/bin/python}"
pytest_runner="${POSTERPRO_PYTEST:-/opt/apps/posterpro/repo/backend/.venv/bin/pytest}"
minimum_free_kb="${POSTERPRO_RELEASE_MIN_FREE_KB:-4194304}"

branch="$(git branch --show-current)"
commit="$(git rev-parse HEAD)"
[[ "$branch" == main ]] || { echo "Refusing non-canonical branch: $branch" >&2; exit 2; }
[[ -z "$(git status --porcelain)" ]] || { echo "Refusing dirty canonical source." >&2; exit 2; }
[[ -L "$active_link" ]] || { echo "Active immutable release link is unavailable." >&2; exit 2; }
base_release="$(readlink -f "$active_link")"
[[ -f "$base_release/release.json" && -f "$base_release/SHA256SUMS" ]] || { echo "Active release is incomplete." >&2; exit 2; }
[[ -x "$python_runner" && -x "$pytest_runner" ]] || { echo "Reviewed backend test environment is unavailable." >&2; exit 2; }
(cd "$base_release" && sha256sum -c SHA256SUMS >/dev/null) || { echo "Active release checksum validation failed." >&2; exit 2; }

active_commit="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["git_commit"])' "$base_release/release.json")"
git merge-base --is-ancestor "$active_commit" "$commit" || { echo "Candidate does not descend from active release." >&2; exit 2; }
git diff --quiet "$active_commit" "$commit" -- frontend bridge browser-extension print-agent || { echo "Frontend, bridge, extension, or print-agent changes require the corresponding full builder." >&2; exit 4; }
git diff --quiet "$active_commit" "$commit" -- backend/migrations backend/runtime-requirements.lock backend/runtime-python-version.txt frontend/package-lock.json frontend/runtime-node-version.txt || { echo "Migration or runtime dependency inputs changed; use the full runtime builder." >&2; exit 4; }
[[ -f "$base_release/backend-venv/bin/python" && -d "$base_release/frontend-runtime" && -f "$base_release/backend-tests.txt" ]] || { echo "Active runtime lacks reusable immutable dependencies or test evidence." >&2; exit 4; }

available_kb="$(df -Pk "$release_root" 2>/dev/null | awk 'NR==2 {print $4}')"
[[ -n "$available_kb" ]] || { mkdir -p "$release_root"; available_kb="$(df -Pk "$release_root" | awk 'NR==2 {print $4}')"; }
(( available_kb >= minimum_free_kb )) || { echo "Insufficient release volume space: ${available_kb}KB available." >&2; exit 3; }
mkdir -p "$(dirname "$lock_path")"
exec 9>"$lock_path"
flock -n 9 || { echo "Another PosterPro release build is active." >&2; exit 3; }

release_id="posterpro-$(date -u +%Y%m%dT%H%M%SZ)-${commit:0:12}"
release_dir="$release_root/$release_id"
[[ ! -e "$release_dir" ]] || { echo "Immutable release already exists: $release_id" >&2; exit 3; }
mkdir -p "$release_dir/source" "$release_dir/test-results"
git archive --format=tar "$commit" | tar -xf - -C "$release_dir/source"
source_root="$release_dir/source"
cp -a --reflink=auto "$base_release/backend-venv" "$release_dir/backend-venv"
cp -a --reflink=auto "$base_release/frontend-runtime" "$release_dir/frontend-runtime"
# Copied virtualenv console scripts contain an absolute shebang from the
# original release. Rewrite only that prefix so the new immutable release no
# longer depends on the old release directory remaining present.
python3 - "$base_release/backend-venv" "$release_dir/backend-venv" <<'PY'
import pathlib, sys
old = str(pathlib.Path(sys.argv[1]))
new = str(pathlib.Path(sys.argv[2]))
for path in (pathlib.Path(sys.argv[2]) / "bin").iterdir():
    if not path.is_file() or path.is_symlink():
        continue
    try:
        data = path.read_bytes()
    except OSError:
        continue
    if data.startswith(b"#!") and old.encode() in data.splitlines()[0]:
        path.write_bytes(data.replace(old.encode(), new.encode(), 1))
PY

export PYTHONPATH="$source_root/backend"
"$release_dir/backend-venv/bin/python" -m compileall -q "$source_root/backend/app" "$source_root/backend/scripts"
(cd "$source_root/backend" && PYTHONPATH="$source_root/backend" "$pytest_runner" -q -p no:cacheprovider tests) > "$release_dir/backend-tests.txt" 2>&1 || { cat "$release_dir/backend-tests.txt"; exit 4; }
PYTHONPATH="$source_root/bridge" "$pytest_runner" -q -p no:cacheprovider "$source_root/bridge/tests" >> "$release_dir/backend-tests.txt" 2>&1 || { cat "$release_dir/backend-tests.txt"; exit 4; }
cp "$release_dir/backend-tests.txt" "$release_dir/test-results/backend-bridge.txt"

python_version="$("$release_dir/backend-venv/bin/python" -c 'import platform; print(platform.python_version())')"
node_version="$(node -p 'process.versions.node')"
expected_python="$(cat "$source_root/backend/runtime-python-version.txt")"
expected_node="$(cat "$source_root/frontend/runtime-node-version.txt")"
[[ "$python_version" == "$expected_python" && "$node_version" == "$expected_node" ]] || { echo "Reused runtime versions do not match source declarations." >&2; exit 4; }

python_lock_sha="$(sha256sum "$source_root/backend/runtime-requirements.lock" | awk '{print $1}')"
node_lock_sha="$(sha256sum "$source_root/frontend/package-lock.json" | awk '{print $1}')"
feature_sha="$(sha256sum "$source_root/ops/FEATURE_MANIFEST.csv" | awk '{print $1}')"
backend_bridge_sha="$("$source_root/ops/release/source_tree_fingerprint.py" "$source_root" backend/app backend/tests backend/migrations backend/runtime-requirements.lock backend/runtime-python-version.txt bridge)"
frontend_build_id="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("frontend_build_id",""))' "$base_release/release.json")"
schema_version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("database_schema_version",""))' "$base_release/release.json")"
migration_plan="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("migration_plan",""))' "$base_release/release.json")"
[[ -n "$frontend_build_id" && -n "$schema_version" && -n "$migration_plan" ]] || { echo "Active release lacks frontend or migration compatibility evidence." >&2; exit 4; }

python3 - "$release_dir/release.json" <<PY
import json,sys
manifest={
  "release_id":"$release_id", "artifact_kind":"runtime_candidate", "production_eligible":False,
  "canonical_branch":"main", "git_commit":"$commit", "backend_commit":"$commit",
  "frontend_source_commit":"$commit", "frontend_build_id":"$frontend_build_id",
  "python_version":"$python_version", "node_version":"$node_version",
  "python_lock_sha256":"$python_lock_sha", "node_lock_sha256":"$node_lock_sha",
  "backend_bridge_source_sha256":"$backend_bridge_sha", "backend_test_evidence_reused_from":None,
  "database_schema_version":"$schema_version", "feature_manifest_sha256":"$feature_sha",
  "migration_plan":"$migration_plan", "built_at_utc":"$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "requires_operator_approval":True, "persistent_storage_root":"/mnt/posterprodata/app",
  "environment_file_reference":"/opt/apps/posterpro/repo/backend/.env",
  "physical_printing_enabled":False,
  "candidate_only_reason":"Backend-only release candidate; frontend runtime and dependency artifacts reused from the active immutable release after source, lockfile, and build identity checks.",
  "reused_frontend_release_id":"$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("release_id",""))' "$base_release/release.json")",
  "reused_frontend_artifact_sha256":"$(find "$base_release/frontend-runtime" -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')"
}
open(sys.argv[1],"w").write(json.dumps(manifest,indent=2)+"\\n")
PY
cat > "$release_dir/release.env" <<EOF
POSTERPRO_RELEASE_ID=$release_id
POSTERPRO_BACKEND_COMMIT=$commit
POSTERPRO_FRONTEND_BUILD_ID=$frontend_build_id
POSTERPRO_SCHEMA_VERSION=$schema_version
POSTERPRO_DEPLOYMENT_TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

(
  cd "$release_dir"
  find source backend-venv frontend-runtime test-results -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
  sha256sum release.json release.env backend-tests.txt >> SHA256SUMS
)
"$source_root/ops/release/runtime_preflight.sh" "$release_dir"
chmod -R a-w "$release_dir"
echo "$release_dir"
