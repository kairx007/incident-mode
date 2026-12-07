#!/usr/bin/env bash
# End-to-end check of the base pipeline against a running stack (`make up`).
set -euo pipefail
cd "$(dirname "$0")/.."

start=$(date +%s)
trap './demo-app/payment-failure.py off >/dev/null' EXIT

# retry <description> <command...>: wait up to 60s for the command to succeed.
retry() {
  local what=$1 i
  shift
  for i in $(seq 30); do
    if "$@"; then echo "ok   $what"; return; fi
    sleep 2
  done
  echo "FAIL $what" >&2
  exit 1
}

# Number of payment log lines of one level since this run started.
logs() { # <port> <level>
  curl -fsS --get "http://127.0.0.1:$1/loki/api/v1/query_range" \
    --data-urlencode "query={service_name=\"payment\"} | severity_text=~\"$2\"" \
    --data-urlencode "start=$start" | jq '[.data.result[].values[]] | length'
}
has_logs() { [ "$(logs "$@")" -gt 0 ]; }

has_error_trace() { # <port>
  curl -fsS --get "http://127.0.0.1:$1/api/search" \
    --data-urlencode 'q={resource.service.name="payment" && status=error}' \
    --data-urlencode "start=$start" --data-urlencode "end=$(date +%s)" |
    jq -e '(.traces // []) | length > 0' >/dev/null
}

prom() {
  curl -fsS --get http://127.0.0.1:9090/api/v1/query --data-urlencode "query=$1" |
    jq -r '.data.result[0].value[1] // "0"'
}
positive() { [ "$(prom "$1" | cut -d. -f1)" -gt 0 ]; }

./demo-app/payment-failure.py 100%
sleep 2
if docker compose exec -T load-generator python /load.py --once; then
  echo "FAIL checkout succeeded with paymentFailure=100%" >&2
  exit 1
fi

retry "buffer Loki has payment DEBUG logs (OTLP)" has_logs 3101 debug
retry "main Loki has payment INFO or WARN logs" has_logs 3100 'info|warn'
[ "$(logs 3100 debug)" -eq 0 ] || { echo "FAIL main Loki has DEBUG logs" >&2; exit 1; }
echo "ok   main Loki has no payment DEBUG logs"
retry "main Tempo has payment error traces" has_error_trace 3200
retry "buffer Tempo has payment error traces" has_error_trace 3201
retry "span metrics count payment errors" positive \
  'sum(traces_span_metrics_calls_total{service_name="payment",status_code="STATUS_CODE_ERROR"})'
retry "application metrics reach Prometheus" positive 'sum(demo_payment_transactions_total)'

# Span metrics are fed before sampling: their total tracks every span received.
# They flush every 15s, so compare with the received total from a minute ago.
retry "span metrics cover all received spans" positive \
  'sum(traces_span_metrics_calls_total) >= bool sum(otelcol_receiver_accepted_spans_total offset 1m)'
echo "     received=$(prom 'sum(otelcol_receiver_accepted_spans_total)')" \
  "span_metrics=$(prom 'sum(traces_span_metrics_calls_total)')" \
  "sent_to_both_tempos=$(prom 'sum(otelcol_exporter_sent_spans_total)')"
