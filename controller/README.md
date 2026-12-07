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

## In the stack

`make up` generates `.env.local` (Grafana `admin` password, webhook secret,
override token), builds the image and starts everything. Start the stack with
`make up`, not plain `docker compose up`, or the controller has no secrets.

- The `grafana-init` service creates the annotation token (`GRAFANA_TOKEN_FILE`).
- `grafana/provisioning/alerting/` holds the payment error rule and the signed
  webhook contact point.
- A `grafana-data` volume made before this change keeps its old admin password,
  so `grafana-init` fails. Set `GRAFANA_ADMIN_PASSWORD` in `.env.local` to it.

Try the whole loop: `./demo-app/payment-failure.py 100%`, then `off`.
