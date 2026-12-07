# Controller

Port 8080. State lives in `/data` (mount a volume).

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /webhook` | HMAC signature | Grafana alerts. The alert needs a `service_name` or `service` label. |
| `POST /override/<service>` | bearer token | Switch on (409 on cooldown or cap) |
| `DELETE /override/<service>` | bearer token | Switch off |
| `GET /override` | bearer token | Active services |
| `GET /metrics`, `GET /healthz` | none | |

| Variable | Default |
|---|---|
| `WEBHOOK_SECRET`, `OVERRIDE_TOKEN` | required |
| `GRAFANA_TOKEN` | unset: no annotations |
| `GRAFANA_URL` | `http://grafana:3000` |
| `TTL_SECONDS` / `COOLDOWN_SECONDS` / `MAX_ACTIVE` | 900 / 300 / 2 |

Backfill uses `http://loki-buffer:3100` and `http://loki:3100`.

## Grafana setup

Webhook contact point, HMAC signature section: secret = `WEBHOOK_SECRET`, header
`X-Grafana-Alerting-Signature`, timestamp header `X-Grafana-Alerting-Timestamp`
(required; unsigned timestamps are rejected).

Annotation token (a service account with the Editor role):

```sh
curl -u admin:$ADMIN_PASSWORD -H 'Content-Type: application/json' \
  -d '{"name":"incident-mode","role":"Editor"}' http://127.0.0.1:3000/api/serviceaccounts
curl -u admin:$ADMIN_PASSWORD -H 'Content-Type: application/json' \
  -d '{"name":"controller"}' http://127.0.0.1:3000/api/serviceaccounts/<id>/tokens
```
