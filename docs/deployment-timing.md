# Deployment timing

`Deploy to DigitalOcean` exports an allowlist of rollout metadata after the
existing signature, release, compatibility and health checks. A separate
`Report deployment timing` job then writes the Actions summary and a JSON
artifact named `deployment-metrics-<run id>-<attempt>`, retained for 90 days.
It has read-only repository/Actions/PR permissions and no production environment
or SSH credentials. Reporting code is checked out explicitly from this
repository's trusted `main` branch. Reporting errors do not change the rollout result.
The reporting job explicitly accepts manual dispatches or main-branch push/manual
deliveries from this non-fork repository; its checkout uses the fixed repository
name and `main` ref, independent of workflow-run payload revisions.

The report reads timestamps from the deployment attempt's own jobs API, with
second precision. It measures image pull, signature verification, release checks,
frontend compatibility, baseline, SSH rollout, public health and rollback. A
queued reporting job cannot increase the measured deployment time.

`merge_to_prod_seconds` uses the matching merged PR's `merged_at` and the
successful SSH step's `completed_at`. It is populated only for the `deployed`
outcome. `merge_to_attempt_seconds` and `attempt_to_rollout_seconds` separate the
wait before a retry from the execution of that retry. `run_created_at` preserves
the original workflow creation time; `attempt_started_at` identifies this attempt.

Skipped/superseded runs, failures and rollbacks retain their own outcomes and do
not become fast successful deployments. A report-only rerun cannot reuse rollout
context from another attempt. Failed eligibility jobs do not start reporting.

Timing follows the release revision from the cosign-verified image signature,
not the PR candidate's source label. An unchanged candidate can carry a different
source SHA while being promoted for the new main revision. A manual deployment
of an older image is timed against that image's release and sets
`image_matches_requested_revision` to false. Missing/ambiguous image claims or a
missing matching merged main PR leave merge timing unavailable; commit dates
are never substituted for merge dates.

For historical production statistics, select records with
`environment == "production"`, `outcome == "deployed"` and a non-null
`merge_to_prod_seconds`. Keep manual old-image deployments and delayed retries
visible or explicitly exclude them when calculating an execution-speed metric.
Use `trigger_event`, `run_attempt` and both wait/execution durations to explain
such exclusions. The artifact contains only revision/image IDs, timestamps,
outcomes and health states; no connection credentials or raw logs.
