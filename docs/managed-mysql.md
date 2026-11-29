# Moving production MySQL to DigitalOcean Managed MySQL

Production used to run MySQL, Redis and the API in one Compose project on one
Droplet, so losing the host meant restoring the database from a backup. This
runbook moves the database to a DigitalOcean Managed MySQL cluster and puts a
reserved IP in front of the Droplet. After it:

- the database survives the loss of the Droplet, and DigitalOcean replaces a
  failed database node itself. Point-in-time recovery covers the last 7 days;
- the Droplet keeps only stateless services (API, Redis for rate limits, Caddy
  and the web app). If the host is lost, a new Droplet is provisioned and the
  reserved IP is moved to it. No database restore is needed;
- the daily encrypted backup and its restore drill keep working. The dump now
  comes from the managed server through a pinned `mysql:8.4` client container.

The on-host database stays the default. A Droplet switches only when its
private backend `.env` contains `DATABASE_MODE=managed`.

## How the switch works

| | on-host (default) | managed |
|---|---|---|
| Compose profile | `local-database` (starts `mysql`) | none (no `mysql` container) |
| API `DB_URL` host | `mysql:3306` | `DB_HOST:DB_PORT`, `sslMode=DB_SSL_MODE` |
| Backup source | `docker exec` into the `mysql` container | `docker run --rm` of `MYSQL_IMAGE` against `DB_HOST` as `MYSQL_ADMIN_USER` |

`rollout.sh` reads `DATABASE_MODE` from the backend `.env` and sets
`COMPOSE_PROFILES` itself. In managed mode it refuses to roll back to a release
from before this change, because that release would connect to the on-host
database, which stops holding current data at the cutover.

## 1. Create the resources (DigitalOcean control panel)

1. **Managed MySQL**: Databases → Create → MySQL 8.4, region **fra1**, the same
   VPC as `quiz-project-prod`, plan *Basic, 1 vCPU / 1 GB, 1 node*.
   - *Settings → Trusted sources*: add the Droplet `quiz-project-prod`.
   - *Users & Databases*: create database `quizproject` and user `quiz_app`.
   - Note the **private network** host, the port (`25060`), the `quiz_app`
     password and the `doadmin` password.
2. **Reserved IP**: Networking → Reserved IPs → assign one to `quiz-project-prod`.
   - Cloudflare DNS: point `@` and `www` at the reserved IP (still DNS only).
   - GitHub `production` environment: if `DO_HOST` is an IP, set it to the
     reserved IP and add its key to `DO_KNOWN_HOSTS`
     (`ssh-keyscan -t ed25519 <reserved-ip>`). The host key does not change.

## 2. Deploy this change while still on the on-host database

Deploy the backend as usual. Nothing changes yet: the `local-database` profile
keeps `mysql` running exactly as before, and the new release is the one the
managed mode can roll back to.

## 3. Cutover (about 5 minutes of API downtime)

On the Droplet, as the deploy user:

```bash
cd /opt/quizproject/production/backend
project=$(cat .compose-project 2>/dev/null || echo quizproject-production-backend)
dc() {
  COMPOSE_PROFILES=local-database docker compose --project-name "$project" \
    --env-file .env --env-file current/image.env --file current/compose.yaml "$@"
}
# Pin the client image used for managed dumps to the digest already running.
docker image inspect --format '{{index .RepoDigests 0}}' "$(docker inspect --format '{{.Image}}' "$(dc ps -q mysql)")"

read -rp 'Managed MySQL private host: ' DB_HOST
read -rsp 'doadmin password: ' MYSQL_PWD; echo
export MYSQL_PWD

dc stop api
dc exec -T mysql sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump --user=root \
    --single-transaction --set-gtid-purged=OFF --routines --events --triggers \
    --hex-blob --no-tablespaces "$MYSQL_DATABASE"' |
  docker run --rm -i --env MYSQL_PWD mysql:8.4 \
    mysql --host="$DB_HOST" --port=25060 --user=doadmin --ssl-mode=REQUIRED quizproject
unset MYSQL_PWD
```

Keep the on-host settings for a rollback, then edit `.env` (both stay mode `600`):

```bash
cp -p .env .env.before-managed
```

Values may be written plain or single-quoted, as `adopt-existing.py` writes them.

```dotenv
DATABASE_MODE=managed
DB_HOST=<private host>
DB_PORT=25060
DB_SSL_MODE=REQUIRED
MYSQL_PASSWORD=<quiz_app password from DigitalOcean>
MYSQL_ADMIN_USER=doadmin
MYSQL_ROOT_PASSWORD=<doadmin password>
MYSQL_IMAGE=<the mysql@sha256:... printed above>
```

Run the **Deploy to DigitalOcean** workflow for the backend with the current
image. The API comes back connected to the managed database, and the
`production-health` check should pass again.

Stop the old database, but keep its volume as a fallback for a week:

```bash
dc stop mysql
```

**Going back** (only before new writes matter): restore the saved settings
with `cp -p .env.before-managed .env`, so `DB_HOST`, `DB_PORT` and both MySQL
passwords match the on-host volume again. Then run `dc start mysql` and
redeploy. Anything written to the managed database in the meantime is not
copied back.

## 4. Check the safety net

- Run **Production database backup** by hand. It should dump from the managed
  server and pass the isolated restore and API drill as before.
- In the DigitalOcean panel, check that the cluster shows daily backups and
  point-in-time recovery.

## Later

- The Droplet can be smaller now (`s-1vcpu-2gb`). DigitalOcean cannot shrink an
  80 GB disk in place, so this means a new Droplet and moving the reserved IP.
  That also rehearses host replacement.
- Adding a standby node to the cluster gives automatic database failover
  within seconds. Standby is not offered on the 1 GB plan, so it needs the
  2 GB plan.
- `DB_SSL_MODE=REQUIRED` encrypts traffic but does not verify the server
  certificate. The traffic stays inside the VPC. Verifying it (`VERIFY_CA`)
  needs the cluster CA mounted into the API as a trust store.
