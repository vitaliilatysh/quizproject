# Production metrics

Production is one Droplet, so metrics come from two places:

| What | Collected by | Where to look | Cost |
| --- | --- | --- | --- |
| Droplet CPU, memory, disk, load, bandwidth | DigitalOcean Monitoring agent (already installed on `quiz-project-prod`) | DigitalOcean → Droplet → Graphs; alerts under Monitoring | free |
| API: HTTP rate/latency/errors, JVM, Hikari pool, Redis, rate limiting, `quiz_*` business counters | Grafana Alloy (`alloy` service in `deploy/digitalocean/compose.yaml`) scraping `api:9081/actuator/prometheus` | Grafana Cloud | free tier |

The management port (9081) is never published through Caddy. Alloy reaches it on
the compose network and pushes samples out with `remote_write`, so nothing new is
opened to the internet.

## 1. Droplet alerts (DigitalOcean)

The agent already reports; only alert policies are missing. In the DigitalOcean
control panel open **Monitoring → Create alert policy** (or Droplet → Monitoring),
select `quiz-project-prod` and add:

| Metric | Condition | Window |
| --- | --- | --- |
| CPU % | above 85 | 10 min |
| Memory % | above 90 | 5 min |
| Disk utilisation % | above 80 | 5 min |
| Load 1 min | above 4 | 10 min |

Send them to the account email (and Slack if wanted). These alerts still fire when
the API itself is down, which is why they are not left to Grafana.

## 2. Application metrics (Grafana Cloud)

### One-time setup

1. Create a free Grafana Cloud account and stack (pick an EU region).
2. In the stack, open **Connections → Add new connection → Hosted Prometheus
   metrics** and note the **remote write URL** (ends in `/api/prom/push`) and the
   numeric **username / instance ID**.
3. Under **Administration → Cloud access policies** create a policy with the
   `metrics:write` scope (add `logs:write` too: the same Alloy ships logs, see
   [production logs](production-logs.md)) and create a token for it.
4. On the Droplet, append to `/opt/quizproject/production/backend/.env`
   (keep the file mode `600`):

   ```dotenv
   COMPOSE_PROFILES=metrics
   GRAFANA_CLOUD_PROM_URL=https://prometheus-prod-XX-prod-eu-west-X.grafana.net/api/prom/push
   GRAFANA_CLOUD_PROM_USER=1234567
   GRAFANA_CLOUD_API_TOKEN=glc_...
   ```

5. Run **Deploy to DigitalOcean** (workflow_dispatch, production) or wait for the
   next merge. The rollout starts `alloy` alongside the API.

`COMPOSE_PROFILES=metrics` is what switches Alloy on: without it the service is
skipped and deploys behave exactly as before. To switch it off again, remove the
line and run `docker compose ... rm --stop alloy` once on the Droplet.

### Check it works

In Grafana → **Explore**, choose the `grafanacloud-*-prom` data source and run
`up{job="quizproject-api"}`. It should be `1` within two minutes of the deploy.
If it is missing, `docker logs` of the `alloy` container shows scrape or
`remote_write` errors (a 401 means a wrong user/token).

### Dashboards

Import from **Dashboards → New → Import**:

- `4701` — JVM (Micrometer)
- `19004` — Spring Boot 3.x Statistics (if the ID ever changes, search the
  Grafana dashboard catalogue for that name; it reads the same Micrometer names)

Useful queries:

```promql
# Requests per second by status
sum by (status) (rate(http_server_requests_seconds_count{job="quizproject-api"}[5m]))

# p95 latency per endpoint
histogram_quantile(0.95, sum by (le, uri) (rate(http_server_requests_seconds_bucket{job="quizproject-api"}[5m])))

# Share of 5xx responses
sum(rate(http_server_requests_seconds_count{job="quizproject-api", status=~"5.."}[5m]))
  / sum(rate(http_server_requests_seconds_count{job="quizproject-api"}[5m]))

# Quiz activity
sum by (state) (increase(quiz_attempts_total[1h]))
sum by (outcome) (increase(quiz_authentication_attempts_total[1h]))
```

Suggested Grafana alert rules: 5xx share above 5% for 10 minutes, p95 latency
above 1 s for 10 minutes, and `absent(up{job="quizproject-api"} == 1)` for 5
minutes (Alloy or the API stopped reporting).

### Staying inside the free tier

The free tier counts active series (10k). The largest source used to be the HTTP
latency histogram: Micrometer's percentile histogram publishes about 70 buckets
for every URI/method/status combination. `application.yml` now publishes seven
fixed buckets (50 ms … 5 s) instead, which keeps the whole API at roughly a
thousand series. Check **Administration → Usage insights** after the first day.
