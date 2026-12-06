# Production logs

Every container on the Droplet (MySQL, Redis, API, the frontend's nginx and
Caddy) writes to Docker's `json-file` driver, capped at 3 × 10 MB per container.
That is enough for a quick `docker compose logs`, but it lives on the same disk
as everything else: if the Droplet dies or is rebuilt, the logs that explain why
die with it. The `alloy` service (shared with [production metrics](production-metrics.md))
therefore ships a copy of every line to Grafana Cloud Logs (Loki).

How it works:

- Alloy mounts `/var/lib/docker/containers` **read-only** and tails the
  `*-json.log` files. It does **not** mount `docker.sock`: access to the socket
  is root on the host.
- Both compose files add `labels: com.docker.compose.project,com.docker.compose.service`
  to the json-file options, so each line carries its service name. Alloy turns
  that into the `service` and `project` labels; `stream` (stdout/stderr),
  `level` (for the JSON logs of Spring and Caddy) and `environment` are added too.
- Read positions live in the `quizproject-<env>-alloy-state` volume, so a
  redeploy or reboot continues where it stopped instead of re-sending
  everything.
- Alloy's own log is not shipped (`docker compose logs alloy` on the Droplet).
- Caddy writes a JSON access log (Authorization and cookies redacted by Caddy).

Free tier: 50 GB of logs per month, 14 days of retention. This project produces
a tiny fraction of that.

## One-time setup

1. Use the same Grafana Cloud stack as for metrics (create one if it does not
   exist yet; pick an EU region).
2. In the stack, open **Connections → Add new connection → Hosted logs** (or
   **My Account → stack → Loki → Details**) and note the **URL** (ends in
   `/loki/api/v1/push`) and the numeric **User**.
3. The access policy token needs the `logs:write` scope. If a token was already
   created for metrics, add `logs:write` to its policy; the token itself stays
   the same.
4. On the Droplet, add to `/opt/quizproject/production/backend/.env` (keep
   mode `600`):

   ```dotenv
   COMPOSE_PROFILES=metrics,logs
   GRAFANA_CLOUD_LOKI_URL=https://logs-prod-XXX.grafana.net/loki/api/v1/push
   GRAFANA_CLOUD_LOKI_USER=1234567
   GRAFANA_CLOUD_API_TOKEN=glc_...
   ```

   Either profile starts the same Alloy, and each pipeline runs whenever its
   URL is set: what switches logs on or off is `GRAFANA_CLOUD_LOKI_URL`, the
   profile only decides whether Alloy runs at all.
5. Run **Deploy to DigitalOcean** for the backend (workflow_dispatch,
   production), or wait for the next merge. Redeploy the frontend once as well,
   so its containers are recreated with the new log labels.

## Check it works

Grafana → **Explore** → the `grafanacloud-*-logs` data source:

```logql
{environment="production", service="api"}
{environment="production", service="api", level="ERROR"}
{environment="production", service="edge"} | json | status >= 500
{environment="production"} |= "<correlation id from X-Correlation-ID>"
```

Lines should appear within a minute of the deploy. If nothing arrives, run
`docker compose ... logs alloy` on the Droplet: a `401` means a wrong user or
token, a `403` a token without `logs:write`.

A useful Grafana alert rule: more than 10 `level="ERROR"` lines from `api` in 5
minutes.

## Switching it off

Remove `GRAFANA_CLOUD_LOKI_URL` (and the Loki user) from the backend `.env` and
redeploy; with no URL the log pipeline stays idle. Removing only `logs` from
`COMPOSE_PROFILES` is not enough while `metrics` keeps Alloy running.
