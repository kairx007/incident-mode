# Incident Mode: project brief and agreed decisions

Observability Hackathon 2026 (Grafana & Friends Mumbai). Final: 19 Dec 2026. Team of 3, aiming to win.
Judges reward a working live demo, feasibility, metrics + logs + traces used together, and reusability.
License: Apache 2.0.

## Product
Telemetry is cheap by default. When an alert fires, only the affected service switches to full detail,
and switches back when it ends. Tagline: "Pay for debug data only when there's something to debug."

| Signal | Normal | Incident (affected service only) |
|---|---|---|
| Traces | tail sample ~5% + all errors and slow | 100% |
| Logs | drop DEBUG | all levels |
| Profiles | off | Pyroscope on |
| Metrics | low-cardinality | extra detailed labels |

## Design decisions (do not change without asking the user)
1. No application code changes to use Incident Mode. Services send everything to Alloy; Alloy decides.
2. Pre-alert capture: full detail also goes to a buffer Loki and Tempo (~30 min). On switch, copy the
   service's data from the 10 minutes before the alert into main storage.
3. Safety rails: cooldown, cap on concurrent services, auto-revert (TTL 15 min default, or on resolve).
4. Transparency: Grafana annotation per switch; `incident_mode_active{service}`, `incident_mode_switches_total`.

## Components
Compose stack; Alloy pipeline; Python controller (webhooks, state machine, config render + reload,
backfill, annotations, metrics, manual override API); provisioned dashboards (overview with ingest and
estimated rupee cost; incident view); benchmark (always-full vs always-low vs Incident Mode: bytes,
spans, log lines, cost, evidence captured); `make demo`. State machine tests required.

## Agreed in planning
- Add a few `logger.debug` lines to the demo `payment` service and run it at debug level (it has none).
  State this openly in the README. (Confirmed by the user: the payment overlay is the only app code change.)
- "Extra detailed labels" = extra dimensions on span-derived metrics, with a series limit.
  (Recommended; confirm with the user.)
- Production-minded single node: rollback on bad reload, persisted state, TTL survives restart, signed
  webhooks, token on override API, backfill retries/dedup/size limit, health checks, CI.
  Kubernetes, multi-Alloy and HA are roadmap only. (Proposed; confirm with the user.)

## Environment
- AWS EC2 t3a.xlarge (4 vCPU, 16 GB, x86_64), Ubuntu 24.04. Setup: `scripts/setup-ec2.sh`.
- Memory limits on every container. Keep the checkout path and its dependencies. Replace the stock load
  generator with a small low-rate script.
- Grafana (and every other published port) binds to 127.0.0.1; security group allows SSH only.
  Keep the tunnel command in the README.
- eBPF profiling: timebox 2 hours in M1; if it fails, drop profiles from the live demo.

## Pinned versions (checked 7 Dec 2026; verify image tags on first pull)
OTel Demo 3.1.0, Alloy 1.22.0, Grafana 13.3.2, Prometheus 3.16.0, Loki 3.7.11, Tempo 3.1.1, Pyroscope 2.5.1.

## Findings from doc and source checks
- Demo uses `compose.yaml` (layered files). Its `.env` at 3.1.0 says IMAGE_VERSION=3.0.0: check real tags.
- Failure flag `paymentFailure` (off, 10%..100%) in `src/flagd/demo.flagd.json`; error span + WARN log.
- Payment is Node with auto-instrumentation; confirm in M1 that its pino logs arrive over OTLP.
- Filter OTLP logs with `otelcol.processor.filter` (`log_conditions`), per service.name and severity.
- Reload: `/-/reload`, HTTP 400 on bad config. Unverified: whether reload drops traces awaiting a
  sampling decision, and whether the old config keeps running after a failed reload.
- Compute span metrics before sampling. Backfill only DEBUG logs (tag `capture="pre-alert"`).
- Unverified: re-posting Tempo trace-by-id protobuf to OTLP `/v1/traces` (test in M1).
- Loki: 24h minimum applies to `retention_stream`, not `retention_period`; test short buffer retention.
- Still to read: Grafana annotations API, service account tokens, trace-to-profiles datasource config.

## Layout
compose.yaml, Makefile, demo-app/, alloy/config.alloy.tmpl, config/, grafana/, controller/{app,tests}/, scripts/

## Milestones
M1 stack + telemetry (8 Dec) · M2 manual switch (9) · M3 controller + rails (10-11) · M4 pre-alert
capture (12-13) · M5 dashboards + cost (14) · M6 benchmark + `make demo` (15-16) · M7 README with
diagram, GIF, quickstart (17) · rehearsal + backup video (18).
After each milestone, tell the user how to verify it in under 2 minutes.

## Team working rules (from 7 Dec)
- The user delegated completion: do not wait for phase approvals.
- Builds run on the 8 GB Mac for now; the target stays EC2 (x86_64). Images must work on arm64 and amd64.
- Only run containers for your own issue, use `COMPOSE_PROJECT_NAME=im-<issue>`, and `down` them when done.
- Do not spawn subagents. Never force-push, commit secrets, prune Docker, or delete volumes you did not create.
