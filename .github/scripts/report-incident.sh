#!/usr/bin/env bash
# Called only by protected production workflows, never by PR tests.
set -euo pipefail
state=${1:?failure, healthy or test is required}
[[ "$state" == failure || "$state" == healthy || "$state" == test ]]
[[ "${GITHUB_REPOSITORY:-}" =~ ^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$ ]]
[[ "${GITHUB_REPOSITORY_OWNER:-}" =~ ^[a-zA-Z0-9-]+$ ]]
[[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]
title='Production monitoring incident'
run="https://github.com/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"

# Optional phone push through ntfy (https://ntfy.sh). ALERT_NTFY_URL is a secret
# topic URL such as https://ntfy.sh/<long-random-topic>; it is never printed.
# Only state changes notify: a new incident, its recovery, or an explicit test.
notify() {
  local kind=$1 headers=()
  if [[ -z "${ALERT_NTFY_URL:-}" ]]; then
    echo "::notice::ALERT_NTFY_URL is not set; push alert skipped."
    return 0
  fi
  [[ "$ALERT_NTFY_URL" =~ ^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/[A-Za-z0-9_-]{8,64}$ ]] || {
    echo "::error::ALERT_NTFY_URL must be https://<host>/<topic>." >&2
    return 1
  }
  case "$kind" in
    failure) headers=(-H 'Title: Quiz production is failing' -H 'Priority: urgent' -H 'Tags: rotating_light')
             message='Production HTTPS, API or database backup check failed.' ;;
    healthy) headers=(-H 'Title: Quiz production recovered' -H 'Priority: default' -H 'Tags: white_check_mark')
             message='HTTPS, API and a fresh verified backup are healthy again.' ;;
    test)    headers=(-H 'Title: Quiz production alert test' -H 'Priority: default' -H 'Tags: bell')
             message='Push alerts for production monitoring are working.' ;;
    *)       echo "::error::Unknown push alert kind." >&2
             return 1 ;;
  esac
  # curl errors never include the topic path; stderr is dropped regardless.
  if ! printf '%s\n' "$message" | curl --fail --silent --max-time 10 --retry 2 --output /dev/null \
      "${headers[@]}" -H "Click: $run" --data-binary @- "$ALERT_NTFY_URL" 2>/dev/null; then
    echo "::error::Push alert delivery failed." >&2
    return 1
  fi
}

if [[ "$state" == test ]]; then
  notify test
  exit
fi
numbers=$(gh api --paginate \
  "repos/$GITHUB_REPOSITORY/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100" \
  --jq '.[] | select(.title == "Production monitoring incident" and .pull_request == null) | .number')
if [[ "$state" == failure && -z "$numbers" ]]; then
  umask 077
  body=$(mktemp "${RUNNER_TEMP:-/tmp}/quiz-incident.XXXXXXXX")
  trap 'rm -f -- "$body"' EXIT
  printf 'Production HTTPS, API or database backup requires attention.\n\nInspect the [workflow run](%s). SQL, backup keys and credentials are excluded from this issue.\n' "$run" > "$body"
  gh issue create --repo "$GITHUB_REPOSITORY" --title "$title" \
    --body-file "$body" --assignee "$GITHUB_REPOSITORY_OWNER" >/dev/null
  notify failure
elif [[ "$state" == healthy ]]; then
  while IFS= read -r number; do
    [[ -n "$number" ]] || continue
    [[ "$number" =~ ^[1-9][0-9]*$ ]]
    gh issue close "$number" --repo "$GITHUB_REPOSITORY" \
      --comment "HTTPS, API and a fresh verified backup are healthy: $run" >/dev/null
  done <<< "$numbers"
  [[ -z "$numbers" ]] || notify healthy
fi
