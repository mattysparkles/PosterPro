#!/usr/bin/env bash
set -euo pipefail

volume="${POSTERPRO_RELEASE_VOLUME:-/opt/apps/posterpro}"
threshold_bytes="${POSTERPRO_RELEASE_MIN_FREE_BYTES:-8589934592}"
state_dir="${STATE_DIRECTORY:-/var/lib/posterpro-release-space-monitor}"
state_file="$state_dir/state"
free_bytes="$(df -B1 --output=avail "$volume" | awk 'NR == 2 {print $1}')"
[[ "$free_bytes" =~ ^[0-9]+$ ]] || { echo "Could not read free bytes for $volume" >&2; exit 2; }
mkdir -p "$state_dir"
previous="$(cat "$state_file" 2>/dev/null || true)"

if (( free_bytes < threshold_bytes )); then
  if [[ "$previous" != "low" ]]; then
    logger -p user.warning -t posterpro-release-space "LOW: $free_bytes bytes free on $volume; build threshold is $threshold_bytes bytes"
  fi
  printf 'low\n' > "$state_file"
else
  if [[ "$previous" == "low" ]]; then
    logger -p user.notice -t posterpro-release-space "RECOVERED: $free_bytes bytes free on $volume; build threshold is $threshold_bytes bytes"
  fi
  printf 'ok\n' > "$state_file"
fi

printf 'free_bytes=%s threshold_bytes=%s state=%s\n' "$free_bytes" "$threshold_bytes" "$(cat "$state_file")"
