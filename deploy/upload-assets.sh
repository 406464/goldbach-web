#!/usr/bin/env bash
# Load the publisher's private settings, then upload the local release.
set +x
set -euo pipefail

deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
target_file="${GOLDBACH_CDN_CONFIG:-$deploy_dir/.env}"
publisher_file="${GOLDBACH_PUBLISHER_CONFIG:-$deploy_dir/.env.publisher}"

set -a
if [[ -f "$target_file" || -n "${GOLDBACH_CDN_CONFIG:-}" ]]; then
  source "$target_file"
fi
if [[ -n "${GOLDBACH_PUBLISHER_CONFIG:-}" || (
      -f "$publisher_file" && -z "${OSS_ACCESS_KEY_ID:-}${OSS_ACCESS_KEY_SECRET:-}${OSS_SESSION_TOKEN:-}${GOLDBACH_OSS_ECS_ROLE:-}"
    ) ]]; then
  # A selected credential file is one identity, including its optional STS token.
  unset OSS_ACCESS_KEY_ID OSS_ACCESS_KEY_SECRET OSS_SESSION_TOKEN GOLDBACH_OSS_ECS_ROLE
  source "$publisher_file"
fi
set +a

exec "${GOLDBACH_PYTHON:-python3}" "$deploy_dir/../tools/build_assets.py" --upload \
  --preview-dir "${GOLDBACH_PREVIEW_DIR:-$deploy_dir/../.local/preview}" "$@"
