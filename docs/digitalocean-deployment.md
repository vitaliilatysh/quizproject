# DigitalOcean Droplet deployment

The deployment target is the existing `quiz-project-prod` Droplet in `fra1`
(`164.92.163.71`, 2 vCPU / 4 GB RAM). No Kubernetes cluster or DigitalOcean API
token is needed by GitHub Actions. The workflow connects over SSH and uses the
public GHCR images already built and signed by container delivery.

Deploy **backend first, frontend second**. The backend creates the shared
`quizproject-production` network. MySQL and Redis stay on a separate internal
network with no published ports; API/actuator ports are not published either.
Caddy publishes 80/443, routes `/api/*` to the backend and serves the frontend
through its existing unprivileged nginx container. Frontend runtime configuration
uses the browser's origin, without rebuilding the image.

## Prepare the existing server once

Inspect existing containers, databases, occupied ports and backup coverage before
the first deployment. These files describe a **new** isolated Compose database;
they do not import or replace an existing application's data. Never run `down -v`
or remove existing Docker volumes to resolve a deployment problem.

Once the SSH credentials below are configured, **DigitalOcean preflight** checks
the connection and reports existing Compose projects, images, volumes, networks,
environment variable **names** and environment-file permissions. It only reads
metadata: environment values, commands, health-check logs and file contents are
excluded. It runs from `master` manually or when its own workflow/inspection code
changes on `master`, and uses the protected `production` environment. No deploy
or container restart is performed. If an existing `quizproject` stack uses
`quizproject_mysql_data`, prepare its migration before the first backend rollout;
the new backend Compose project does not automatically adopt that volume.

### Adopt the existing `quizproject` stack

For the existing `quizproject-api-1`, `quizproject-mysql-1` and `quizproject-redis-1`
containers, prepare the production directories as `deploy`, then run **Prepare
existing DigitalOcean deployment**. This workflow runs from `master`, manually
or when its own preparation files change there. It uses the same production SSH
secrets and a host lock shared with both rollout workflows.

Preparation reads credentials directly from the existing containers on the
Droplet. It checks that backend/MySQL/Redis credentials and persistent volumes
agree, then validates a private rollback Compose snapshot of the current images,
ports, mounts, networks, health checks and security settings. A consistent MySQL
dump is compressed under `/opt/quizproject/production/backups/` with mode 0600.
Preparation does not restart or replace any application containers.

After backup, preparation creates the two server `.env` files with the existing
database passwords, Redis password and JWT secret. It pins the current MySQL and
Redis image digests and sets `MYSQL_DATA_VOLUME=quizproject_mysql_data` with
`MYSQL_DATA_EXTERNAL=true`. The private backend `.compose-project` marker selects
the existing `quizproject` Compose project. The first normal rollout therefore
replaces services in that project, using the original database volume; it does
not start a second MySQL against the same data directory. New environments
without this marker retain the usual environment/component project names.

The initial `backend/current` points to the private `releases/0-0` snapshot, so
the first rollout has a previous configuration for recovery. That snapshot
contains resolved credentials and is mode 0600 inside a mode 0700 directory;
never upload it or the database dump as an artifact. Repeating preparation after
success preserves credentials and the current release. A failed installation
cleans only its newly created state files and retains completed backups.

Once preparation succeeds, deploy backend first and frontend second using the
normal **Deploy to DigitalOcean** workflows. Bootstrap origin is
`http://164.92.163.71`; set the server origin/site to a trusted HTTPS origin before
using real credentials. Image rollback still does not reverse Flyway migrations;
the MySQL dump is the separate database recovery point.

Install Docker Engine and the Compose v2 plugin following the
[official Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/).
Use a dedicated SSH account, for example `deploy`, with access to Docker. Docker
access grants administrative control of the host, so restrict this account's
authorized keys to the deployment keys. Do not give it a password login.

As an administrator, create its deployment directory:

```sh
sudo install -d -m 0700 -o deploy -g deploy /opt/quizproject
```

Copy `deploy/digitalocean/prepare-env.py` from the backend repository to the
server. Run it as `deploy`, initially with the IP address if no domain is ready:

```sh
python3 prepare-env.py --environment production --origin http://164.92.163.71
```

This creates `/opt/quizproject/production/backend/.env` and
`/opt/quizproject/production/frontend/.env` with mode 0600. Database passwords,
Redis password and the JWT signing secret are generated **on the server** and are
never printed, copied to Actions or committed to Git. Existing files cause the
command to refuse; rerunning it cannot silently rotate database credentials.

For a domain already pointing to this Droplet, pass `--origin https://quiz.your-domain.com`
instead. Caddy obtains and renews certificates and persists them in Docker
volumes. When adding a domain later, update backend `PUBLIC_ORIGIN` and frontend
`SITE_ADDRESS` and `TLS_SERVER_NAME` in the server's `.env` files and redeploy both components.

A paid domain is not required for HTTPS. The frontend's Caddy 2.11+ configuration
can request a trusted Let's Encrypt IP certificate using the `shortlived` profile
(160-hour validity with automatic renewal). Setup records `TLS_SERVER_NAME` for
clients that connect by IP without sending SNI. For the existing HTTP deployment,
deploy the updated frontend configuration, then run its **Configure DigitalOcean
HTTPS** workflow from `main`: inspect first, then enable. It updates both server
origins under the shared lock, keeps private backups and restores the previous
settings if certificate or public endpoint verification fails.

HTTP on an IP is for initial connectivity checks; configure trusted HTTPS
before sending passwords or other sensitive data. The domain is not purchased
by these workflows. Only public 80/443 and the intended SSH port should be
reachable. MySQL, Redis, API and actuator have no host port mappings.

## Configure both GitHub repositories

In the `production` GitHub environment in **both** repositories, set:

| Type | Name | Value |
| --- | --- | --- |
| Variable | `DO_HOST` | `164.92.163.71` |
| Variable | `DO_PUBLIC_ORIGIN` | `https://quizyourself.org` once the domain is enabled (backend only; optional) |
| Variable | `DO_SSH_USER` | `deploy` (default) |
| Variable | `DO_SSH_PORT` | `22` (default) |
| Secret | `DO_SSH_KEY` | Private key whose public key is authorized for `deploy` |
| Secret | `DO_KNOWN_HOSTS` | Verified OpenSSH known-hosts entry for the Droplet |

`DO_HOST` stays the Droplet IP even after a domain is enabled: SSH, deploys and
backups connect to it directly. `DO_PUBLIC_ORIGIN` is what **Production health**
checks and what **Prepare DigitalOcean** writes as `PUBLIC_ORIGIN`; without it
both fall back to the IP.

## Custom domain

The domain switch is run from the frontend repository; see its
[DigitalOcean README](https://github.com/vitaliilatysh/quizproject-web/blob/main/deploy/digitalocean/README.md#serving-the-site-on-a-domain).
In short: point `A` records for `@` and `www` at `DO_HOST`, run **Configure
DigitalOcean HTTPS** with `domain=<domain>` (`inspect`, then `enable`), and then set
`DO_PUBLIC_ORIGIN=https://<domain>` here. The workflow sets this backend's
`PUBLIC_ORIGIN`, and therefore `CORS_ALLOWED_ORIGINS`, to the domain; no image
rebuild is needed.

Verify the server host-key fingerprint through the DigitalOcean console or an
existing trusted SSH session before saving the known-hosts entry. The workflow
uses `StrictHostKeyChecking=yes` and never accepts an unverified `ssh-keyscan`
result. For nonstandard SSH ports, use the `[host]:port` known-hosts format.
Never paste the private key into a chat, command-line argument or Git file.

For scheduled backups, the **backend** environment also needs the secret
`BACKUP_AGE_IDENTITY`. Keep a recovery copy outside GitHub and the Droplet, then
run **Production database backup** once and require a successful restore check.
See [backup setup, retention and recovery](database-recovery.md). The frontend
repository does not need this identity.

Existing GitHub environment protection remains effective. Retain production
reviewers where configured (an automatic run then waits for approval).

Production deploys automatically: every successful container delivery from the
default branch (a push, including a Dependabot auto-merge) triggers
**Deploy to DigitalOcean** for `production`. The release gate waits up to 25
minutes for the other required checks of that commit and fails closed. An
automatic run whose commit is no longer the branch head deploys nothing, so
out-of-order deliveries can never roll production back; the newer commit's run
ships it instead.

A manual **Deploy to DigitalOcean** dispatch, selecting the default branch and
`production`, stays available for redeploys. The image tag defaults to
`sha-<commit>`; an older published tag can be selected for an explicit image
rollback. Manual runs skip the branch-head check. The `staging` choice remains
for a separately prepared staging server; it is never selected automatically.

## What a deployment does

1. Resolve the selected published image to an immutable digest and verify its
   cosign signature came from this repository's default-branch delivery workflow.
2. Before production, require successful CI, SonarCloud and container delivery
   for both the signed image revision and deployment checkout. Frontend also
   requires full-stack E2E. Missing, skipped or failed release checks block it.
3. Copy only the reviewed Compose/proxy/release files to a new directory under
   `/opt/quizproject/<environment>/<component>/releases/<run>-<attempt>`.
4. Acquire the shared host lock, validate Compose without printing resolved
   secrets, pull the application image and wait for all service health checks.
5. Switch `current` only after success. On a failed start, reapply the previous
   release and wait for health. On the first failure there is no prior release;
   data volumes are left intact for diagnosis. No deploy removes volumes.
6. Check production through the public origin (`DO_PUBLIC_ORIGIN`) before and
   after the rollout with `deploy/digitalocean/post_deploy_check.py`: the backend
   checks the public catalogue API, the frontend also `/healthz` and the page. If
   production was healthy before and stays unhealthy for about a minute after,
   the workflow verifies the signature of the image that ran before and ships it
   again as release `<run>-<attempt>-rollback`, then checks once more. The run
   stays red either way, so a rolled-back release is never mistaken for a
   success. When production was already unhealthy, nothing is rolled back
   automatically. Without `DO_PUBLIC_ORIGIN` the check is skipped with a warning.

The two repositories share a server-side lock because GitHub concurrency groups
do not coordinate across repositories. Application deployments do not explicitly
pull newer MySQL/Redis/Caddy tags; review infrastructure upgrades separately.
Missing infrastructure images are pulled on first startup. Current single-host
Compose rollout can briefly interrupt requests; this is not a multi-node setup.

An image rollback does **not** undo Flyway database migrations. Review schema
compatibility before rolling back. MySQL data persists in the backend project's
named volume. The backend's daily encrypted off-host backup retains 14 days of
artifacts and verifies each restore plus the matching API on a runner after its identity is configured.
Its health workflow checks HTTPS, API, certificate lifetime and backup freshness
every 15 minutes. See the [database recovery procedure](database-recovery.md) for
activation, alerts and incident cutover. Local Docker volume persistence is not
a backup.

Droplet resource alerts and the optional Grafana Alloy metrics shipper are
described in [production metrics](production-metrics.md); the same Alloy ships
container logs off the Droplet, see [production logs](production-logs.md).

After deployment, verify `/healthz`, `/runtime-config.js`, `/api/v1/quizzes` and
login/attempt completion over the public HTTPS origin. Inspect failures using
`docker compose ... ps` and bounded service logs on the server. Do not print
resolved Compose environments or upload plaintext database dumps to Actions artifacts.

## Error tracking (Sentry)

Off until a DSN is configured. Unhandled exceptions — every 500 the API answers,
and failures in filters — are reported to Sentry once
`/opt/quizproject/production/backend/.env` on the Droplet has:

```
SENTRY_DSN=https://<key>@o<org>.ingest.<region>.sentry.io/<project>
```

The next backend deployment (any merge to `master`, or **Deploy DigitalOcean**
with `workflow_dispatch`) passes it to the API; `SENTRY_ENVIRONMENT` is the
deployment environment. Remove the line and redeploy to turn it off. Client
errors (4xx) are not reported. With `sentry.send-default-pii: false` no request
bodies, cookies or credential headers (`Authorization`, `Cookie`,
`X-Forwarded-For` and the SDK's other sensitive headers) are sent; ordinary
headers such as `User-Agent` and `Referer` still accompany an event. The web client has its own DSN in the
frontend `.env`; see the frontend repository's `deploy/digitalocean/README.md`.
