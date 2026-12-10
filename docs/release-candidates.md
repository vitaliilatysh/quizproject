# Checked release candidates

The fast path shortens **merge to production** by reusing code and an OCI image
already checked before merge. Pre-merge CI time still counts toward the complete
push-to-production cycle. A three-minute production rollout is a target, not a
guarantee about GitHub runner queues or an unmeasured deployment.

## Eligibility

All conditions are required:

- A single same-repository PR was squash-merged into the current branch head.
- CI, Sonar and container workflows passed on the PR's exact head, on their first
  attempt, within six hours. The latest failure, cancellation or pending run wins.
- CI and Sonar marker artifacts identify the same executed PR merge commit as
  the OCI archive. GitHub's workflow `head_sha` alone is insufficient: for PRs it
  identifies the head branch rather than the temporary checked merge commit.
- That merge commit has the final squash's parent as its base and the PR head as
  its second parent. Its complete Git tree equals the final squash tree.
- Build/control files did not change: `.github`, `deploy`, Docker build files,
  Gradle build/lock/wrapper files, `.gitattributes` and `.gitmodules`.
- The exact immutable archive artifact exists, has not expired and belongs to
  the successful container run and repository. Ambiguous markers or archives fail.

Missing, stale, foreign or mismatched evidence selects the ordinary full pipeline.
Automation changes, direct pushes, non-squash merges and rerun candidates also
use that path. `force_full=true` is available on the three manual check workflows.
The first merge introducing this automation therefore performs a full rollout.
Dependabot PRs without a Sonar token issue no checked Sonar marker and cannot
qualify for reuse; a missing token for ordinary analysis is an error.

## Publication and deployment

Only the main publisher has registry-write/OIDC permissions. It rechecks a
reused candidate immediately before publication, downloads the source run's
archive by artifact ID and verifies its digest and both architecture labels.

The image keeps its **checked source revision**; rewriting that label would
change the artifact. The release tag uses the final squash SHA. The main
workflow signs `release_sha`, `source_sha` and `source_tree` annotations with
cosign, binding the preserved image to the final code.

Deployment reads only cosign-verified annotations, requires equal source/release
trees, confirms the release is on main and gates the release and deployment
manifest commits on their latest main checks. Legacy signatures retain the old
exact-source gate, including manual rollback support.

The default branch is `main`. Historical `master` signatures remain accepted for
rollback. Historical release checks are accepted only for commits at or before
the pre-migration release `eac404a5e2f85a0a29764a0334a70a51f6ff288f`;
new commits require `main` checks. Images now publish under the `main` tag.

The main Sonar dashboard is refreshed after deployment. Reporting runs use a
separate concurrency group and cannot cancel or satisfy the release gate.

## Read-only inspection

In **Publish release → Run workflow**, set `candidate_pr` to a PR number. The
required version field is ignored in inspection mode; no tag or image is written.
Select the feature ref when inspecting changes to this automation before merge.

The report validates real workflow/marker/archive evidence and shows whether the
base is current and control files are unchanged. An inspection never grants reuse
by itself: the post-merge selector independently proves the actual squash.
