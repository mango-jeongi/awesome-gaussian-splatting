#!/usr/bin/env bash
set -euo pipefail

limits=(--max-delete-files 1000 --max-delete-bytes 250000000 --max-scan-bytes 450000000)
if [[ -n ${RECOVERY_FEED_SHA:-} ]]; then
  # Only the manually dispatched midweek workflow supplies this input.
  [[ ${GITHUB_EVENT_NAME:-} == workflow_dispatch && $RECOVERY_FEED_SHA =~ ^[a-f0-9]{40}$ ]] || exit 1
  feed_head=$(git rev-parse refs/remotes/origin/feed)
  [[ $feed_head == "$RECOVERY_FEED_SHA" ]] || { echo "Feed moved since review" >&2; exit 1; }
  git merge-base --is-ancestor "$RECOVERY_FEED_SHA" HEAD
  limits=(--recovery-feed-sha "$RECOVERY_FEED_SHA" --max-delete-files 3000
          --max-delete-bytes 1300000000 --max-scan-bytes 1500000000)
fi

site_bytes=$(du --apparent-size --block-size=1 --summarize docs | cut -f1)
release_budget=$(uv run python -c 'from src.releases import MAX_BYTES; print(MAX_BYTES)')
if (( site_bytes <= release_budget )); then
  uv run python -c 'from pathlib import Path; from src.releases import read_site; read_site(Path("docs"))'
  exit 0
fi

# Protect the candidate, current main, and these previously verified releases.
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
git show origin/main:docs/data/manifest.json > "$RUNNER_TEMP/retained-main-manifest.json"
declare -A retained_digests
current_digest=$(jq -er '.build_digest | select(test("^[a-f0-9]{64}$"))' docs/data/manifest.json)
retained_digests["$current_digest"]=1
retained=()
for manifest in "$RUNNER_TEMP/retained-main-manifest.json" \
  reports/public-manifests/572056d9091426ff25b1ddbd22446784787e739a6bb94e14f743d93372008aa7.json \
  reports/public-manifests/09ad26870a189d9d453af0f3075793fe0276fbd683835e34e844be3530369278.json; do
  digest=$(jq -er '.build_digest | select(test("^[a-f0-9]{64}$"))' "$manifest")
  if [[ ${retained_digests[$digest]+present} ]]; then continue; fi
  retained_digests["$digest"]=1
  retained+=(--retain "$manifest")
done

plan="$RUNNER_TEMP/feed-public-cleanup-plan.json"
receipt="reports/runs/feed-public-cleanup-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}.json"
uv run python -m src.public_cleanup plan --root docs/data "${retained[@]}" \
  "${limits[@]}" --output "$plan"
uv run python -m src.public_cleanup apply --root docs/data --plan "$plan" --receipt "$receipt"

uv run python -c 'from pathlib import Path; from src.releases import read_site; read_site(Path("docs"))'
