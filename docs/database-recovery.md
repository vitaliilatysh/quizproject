# MySQL backup and recovery

The backend's **Production database backup** workflow takes a consistent logical
snapshot at **02:20 UTC daily**, on relevant changes merged into `master`, or by
manual dispatch from `master`. It retains encrypted GitHub Actions artifacts for
**14 days**. Each successful run restores its own snapshot into a fresh, isolated
MySQL and compares a canonical dump of every schema and row with the source.
It then starts the API image recorded in that snapshot and exercises a student
flow against the restored database before removing both containers.

This is a low-cost policy for the single-Droplet learning project: a nominal
24-hour recovery point, not point-in-time recovery. GitHub schedules can be
delayed and public-repository schedules may be disabled after 60 days without
repository activity. Check that both scheduled workflows remain enabled. The
drill times the isolated database/API check; full infrastructure recovery and
operator cutover time have not been established.

## One-time setup

The backend repository's `production` environment needs its existing `DO_HOST`,
`DO_SSH_USER`, `DO_SSH_PORT`, `DO_SSH_KEY` and verified `DO_KNOWN_HOSTS` settings,
plus one new secret: **`BACKUP_AGE_IDENTITY`**. The default SSH user/port are
`deploy`/`22`. Use a dedicated age identity, not the SSH key:

```bash
umask 077
age-keygen -o /secure/quizproject-backup.key
```

Save the complete identity file as the environment secret through GitHub's UI.
Keep another copy in your password manager or another protected location outside
the Droplet and GitHub. Never commit, paste into chat, or print a private identity
in Actions logs. Keep old identities until all backups encrypted to them have
expired when rotating the secret. Losing an identity makes its backups unusable.

After merging and configuring the secret, run **Production database backup →
Run workflow → master**. Require a successful restore step and a downloadable
`production-db-<run-id>-<attempt>` artifact, then run **Production health**.
Until this first successful run, production backup coverage is not established.
Environment protection rules apply to scheduled and manual runs alike; required
reviewers must approve runs if configured.

## Capture, encryption and verification

- The runner sends reviewed Python code over SSH with strict host-key checking.
  It reads the active backend release and adopted Compose project, then holds the
  same server lock as deployments while dumping. Concurrent deployments cannot
  run Flyway migrations during the snapshot; all database tables must be InnoDB.
- The existing MySQL container supplies its root credential internally through
  its environment. It never enters command arguments or leaves the Droplet.
  This reuses the existing Docker-authorized deployment access; it does not
  provision a separate, less privileged database account.
- SQL streams directly through SSH to gzip and authenticated age encryption on
  the runner. No plaintext dump file is created. Only `database.sql.gz.age` and
  `manifest.json` are uploaded. The manifest records creation time, checksums,
  byte count, successful Flyway version and immutable MySQL/API image identities.
  Capture accepts only a new directory inside system temp or `RUNNER_TEMP`;
  canonical path checks reject traversal and symlinks escaping those roots.
- The runner restores using the source's official MySQL 8.4 image digest, a new
  random root credential, no network, no exposed ports and no host mounts. It
  checks the decrypted checksum and compares a complete canonical re-dump.
  The raw SQL checksum stays byte-exact. Canonical comparison only removes a
  redundant column `CHARACTER SET` when the following explicit collation implies
  that same charset; MySQL may add this syntax when restoring legacy tables.
  Data, types, collations, defaults, comments and routine bodies remain significant.
  The temporary containers and their volumes are removed even after restore errors.
  The Droplet never runs a second MySQL for this drill.
- After comparison, the matching API joins the database's network namespace,
  which has no external network, exposed ports or host mounts. The API runs as a
  non-root user with a read-only filesystem, private tmpfs and logging disabled.
  New random database/JWT credentials replace runtime secrets. Redis is not
  exercised: this isolated check uses the supported in-memory rate limiter.
- The API check covers readiness, catalogue/summary, registration, login, profile,
  an owned attempt, completion, saved results and logout. Only a generated student
  is used; its writes stay in the disposable database. For an empty catalogue the
  report explicitly returns `attempt_results=skipped_empty_catalogue`, while the
  account checks still run. CI's seeded catalogue must complete the attempt.
- An encrypted artifact is uploaded before the drill, so a completed snapshot
  survives a failed verification. **A failed workflow's artifact is unverified**
  and must not be treated as a known-good recovery point.

Artifacts live outside the Droplet's failure domain. This adds no DigitalOcean
service, but GitHub storage/usage quotas and repository access rules still apply.
In a public repository, assume encrypted artifacts and manifests can be read by
others; protect the identity accordingly. Repository administrators can delete
artifacts; this is not an immutable archive against account compromise.

The container CI job runs the same capture/encryption/restore/API pipeline against
disposable migrated MySQL data, including Unicode and binary probes. PR tests do
not access the production SSH key, backup identity or database.

## Monitoring and alerts

**Production health** runs at minutes **7, 22, 37 and 52** each hour, with three
attempts per run. It requires trusted HTTPS, frontend `/healthz`, valid public
catalogue/summary responses, at least **24 hours** left on the TLS certificate,
and a successful production backup no older than **36 hours** whose artifact is
still available. A newer failed backup causes an alert even if an older one exists.

Both workflows share a maintenance concurrency group. On failure they open one
`Production monitoring incident` GitHub issue assigned to the repository owner.
Subsequent failures do not add repeated issues/comments. A healthy monitoring run
closes the incident. Enable GitHub notifications for assigned issues and failed
Actions runs to receive these alerts; this is not an independent external uptime
service, and a disabled or unavailable GitHub scheduler cannot alert about itself.

### Phone push alerts (ntfy)

When the `production` environment has an `ALERT_NTFY_URL` secret, the same state
changes also send a phone push through [ntfy](https://ntfy.sh): an **urgent**
push when an incident opens, a normal one when it closes. Repeated failures of an
open incident and healthy runs without an incident stay silent. Without the secret
the workflows behave exactly as before.

1. Install the ntfy app (Android or iOS) and subscribe to a long random topic,
   e.g. the output of `echo "quiz-$(openssl rand -hex 12)"`. The topic name is the
   only credential on the public server, so keep it secret.
2. Add `ALERT_NTFY_URL=https://ntfy.sh/<topic>` as a secret of the `production`
   environment (Settings → Environments → production).
3. Run **Production health → Run workflow** with **test_alert** ticked. It only
   sends a test push; it does not check production or touch issues.

To be woken at night, allow the ntfy app to override Do Not Disturb for urgent
(priority 5) notifications in the phone's settings.

### Independent uptime check

GitHub schedules can be delayed or paused, so pair this with an external monitor
that does not depend on GitHub, for example a free UptimeRobot HTTP(S) monitor on
`https://quizyourself.org/healthz` (5-minute interval, keyword `ok`) with push
alerts in its mobile app. It covers outages only; certificate lifetime, API
content and backup freshness remain the job of **Production health**.

## Download and verify a recovery point

Choose a **successful** production backup run in Actions and record its run ID
and attempt. On a trusted Linux x86-64 recovery machine with Docker, Python 3.12+
and age 1.3.2 installed, use the matching repository revision and:

```bash
umask 077
gh run download RUN_ID --repo vitaliilatysh/quizproject \
  --name production-db-RUN_ID-ATTEMPT --dir /secure/quiz-restore
python3 -B deploy/digitalocean/database-backup.py verify \
  --output /secure/quiz-restore --identity /secure/quizproject-backup.key --application
```

Replace `RUN_ID` and `ATTEMPT` with the selected numbers. The identity must be a
regular file readable only by its owner (`chmod 600`). `verify` always restores
into a disposable instance and removes it afterwards. Its successful JSON report
contains checksum, byte count and overall drill duration, never SQL or passwords.
Keep the encrypted archive and recovery identity separate when storing evidence.
The `application` report lists the API checks and their duration. Omit
`--application` for a database-only check. Application verification needs the
recorded API image to be available in the local Docker cache or registry.

## Incident recovery and application acceptance

1. Record the backup timestamp/checksum, API digest and Flyway version. Verify
   the encrypted archive with the procedure above before attempting recovery.
2. Provision a **separate** recovery MySQL, retain its data volume, and import the
   verified dump there. Use an isolated recovery host, the recorded MySQL digest
   and a secret-supplied MySQL option file; never restore over the live database.
   For an operator-managed recovery, stream rather than save plaintext SQL:

   ```bash
   set -o pipefail
   age --decrypt --identity /secure/quizproject-backup.key \
     /secure/quiz-restore/database.sql.gz.age | gzip --decompress |
     mysql --defaults-extra-file=/secure/mysql-restore.cnf
   ```

   The private option file must target **only the new recovery instance**. The
   dump includes database creation/selection. Check every command's exit status.
3. Start the matching API image against the restored DB. Check Flyway history,
   login, catalogue, completed scores, saved question/answer snapshots and a new
   attempt. Recreate runtime secrets through the secret manager; database backups
   alone do not preserve JWT/Redis credentials, uploads or Caddy certificates.
4. Measure actual data loss and full application recovery time. Record evidence
   without personal data. Repeat acceptance after material schema/infrastructure
   changes. The automated API check does not exercise Redis, frontend, proxy/TLS,
   external routing or the operator's production cutover procedure.
5. For cutover, stop writes and obtain explicit operator approval before changing
   the live DB endpoint. Keep the previous instance until acceptance and rollback
   decisions are complete. An old backup can resurrect revoked sessions:
   invalidate refresh sessions and rotate JWT signing keys at cutover.

No workflow changes the production database endpoint or restores over live data.
