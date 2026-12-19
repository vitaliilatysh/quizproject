# API rollout compatibility with the deployed frontend

The container delivery workflow runs the frontend revision's complete Playwright
suite against the release OCI archive and the signed published frontend image.
This runs in parallel with container smoke/security checks after archive
preparation. The existing required `Container, security and manifests` check
requires browser compatibility too, including when a checked candidate is reused.

The frontend harness is pinned to a full commit SHA. Evidence binds the backend
digest, frontend digest, harness SHA and workflow attempt. A candidate's existing
success is reused only for that exact pair with unexpired evidence and a successful
own-repository container run, in addition to the release-candidate tree/source
validation. Changed images or harness rerun browser tests.

Before production deployment, the gate reads the actual frontend digest from the
server. It accepts only current-attempt evidence from a successful main-branch
`container.yml` or `api-pair.yml` run at the deployment commit. Forks, PR runs,
other workflows, stale attempts, expired/empty records and different image pairs
cannot approve production. A newer matching failure blocks an older success.

If CI tested a different frontend, the gate dispatches this repository's
`api-pair.yml` once with both immutable digests and waits for success. The standard
GitHub token needs Actions write permission only in the deployment job; no
cross-repository write token or production credentials enter the browser workflow.

The rollout checks the frontend digest again after acquiring the shared host
deployment lock, before any Docker operation or active-release change. If the
frontend changed, deployment stops and must be retried against the new pair.
Staging and explicit emergency rollback retain their existing behavior.

The harness tests linux/amd64, matching the production Droplet. Both release
platforms still pass the existing archive validation. Frontend revision tests and
both actual images run behind a disposable same-origin proxy; no Vite-built
application substitutes for the shipped frontend.

The pinned harness installs browser dependencies and starts disposable image
fixtures concurrently. Both processes must succeed before the full Playwright
suite begins; evidence still binds the exact image pair and harness revision.
