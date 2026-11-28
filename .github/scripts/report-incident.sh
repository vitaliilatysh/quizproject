#!/usr/bin/env bash
# Called only by protected production workflows, never by PR tests.
set -euo pipefail
state=${1:?failure or healthy is required}
[[ "$state" == failure || "$state" == healthy ]]
[[ "${GITHUB_REPOSITORY:-}" =~ ^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$ ]]
[[ "${GITHUB_REPOSITORY_OWNER:-}" =~ ^[a-zA-Z0-9-]+$ ]]
[[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]
title='Production monitoring incident'
numbers=$(gh api --paginate \
  "repos/$GITHUB_REPOSITORY/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100" \
  --jq '.[] | select(.title == "Production monitoring incident" and .pull_request == null) | .number')
run="https://github.com/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
if [[ "$state" == failure && -z "$numbers" ]]; then
  umask 077
  body=$(mktemp "${RUNNER_TEMP:-/tmp}/quiz-incident.XXXXXXXX")
  trap 'rm -f -- "$body"' EXIT
  printf 'Production HTTPS, API or database backup requires attention.\n\nInspect the [workflow run](%s). SQL, backup keys and credentials are excluded from this issue.\n' "$run" > "$body"
  gh issue create --repo "$GITHUB_REPOSITORY" --title "$title" \
    --body-file "$body" --assignee "$GITHUB_REPOSITORY_OWNER" >/dev/null
elif [[ "$state" == healthy ]]; then
  while IFS= read -r number; do
    [[ -n "$number" ]] || continue
    [[ "$number" =~ ^[1-9][0-9]*$ ]]
    gh issue close "$number" --repo "$GITHUB_REPOSITORY" \
      --comment "HTTPS, API and a fresh verified backup are healthy: $run" >/dev/null
  done <<< "$numbers"
fi
