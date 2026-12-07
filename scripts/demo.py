#!/usr/bin/env python3
"""The Incident Mode loop on a running stack (`make demo`):
payment fails, the alert switches it to full detail, it recovers and reverts.
"""

import base64
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER = "http://127.0.0.1:8080"
PROMETHEUS = "http://127.0.0.1:9090"
LOKI = "http://127.0.0.1:3100"
TEMPO = "http://127.0.0.1:3200"
GRAFANA = "http://127.0.0.1:3000"
# Normal traffic before the failure, so there is something from before the alert.
WARMUP = 60


def get(url, headers=None, **params):
    request = Request(f"{url}?{urlencode(params)}" if params else url, headers=headers or {})
    with urlopen(request, timeout=20) as response:
        body = response.read().decode()
    return body if url.endswith("/metrics") else json.loads(body)


def wait(what, check, timeout):
    start = time.time()
    while True:
        try:
            found = check()
        except OSError:
            found = None
        if found:
            print(f"ok   {what} ({time.time() - start:.0f}s): {found}", flush=True)
            return
        if time.time() - start > timeout:
            sys.exit(f"FAIL {what}: nothing after {timeout}s")
        time.sleep(3)


def active(value):
    line = f'incident_mode_active{{service="payment"}} {value}'
    return line if line in get(f"{CONTROLLER}/metrics") else None


def log_count(selector, start, end):
    data = get(
        f"{LOKI}/loki/api/v1/query_range",
        query=selector, start=int(start * 1e9), end=int(end * 1e9), limit=1000,
    )
    return sum(len(s["values"]) for s in data["data"]["result"])


def trace_count(start, end):
    data = get(
        f"{TEMPO}/api/search",
        q='{resource.service.name="payment"}', start=int(start), end=int(end), limit=500,
    )
    return len(data.get("traces", []))


def metric(name):
    result = get(f"{PROMETHEUS}/api/v1/query", query=f"sum({name})")["data"]["result"]
    return float(result[0]["value"][1]) if result else 0


def failure(variant):
    subprocess.run([sys.executable, ROOT / "demo-app" / "payment-failure.py", variant], check=True)


def panels():
    """Run every query of the overview dashboard and report the empty ones."""
    secrets = dict(
        line.split("=", 1) for line in (ROOT / ".env.local").read_text().split() if "=" in line
    )
    login = f"admin:{secrets['GRAFANA_ADMIN_PASSWORD']}".encode()
    auth = {"Authorization": "Basic " + base64.b64encode(login).decode()}
    board = get(f"{GRAFANA}/api/dashboards/uid/incident-mode-overview", auth)["dashboard"]
    empty, total = [], 0
    for panel in board["panels"]:
        for target in panel.get("targets", []):
            query = target["expr"]
            for variable, value in (("$__range", "15m"), ("$__rate_interval", "1m"),
                                    ("$price_per_gb", "40")):
                query = query.replace(variable, value)
            total += 1
            if not get(f"{PROMETHEUS}/api/v1/query", query=query)["data"]["result"]:
                empty.append(panel["title"])
    if empty:
        sys.exit(f"FAIL dashboard queries with no data: {empty}")
    print(f"ok   overview dashboard loaded, all {total} queries have data")


def main():
    failure("off")
    wait("controller is up and payment is normal",
         lambda: "payment is in normal mode" if not active(1) else None, 60)
    print(f"     {WARMUP}s of normal traffic...", flush=True)
    time.sleep(WARMUP)
    broke = time.time()
    try:
        failure("100%")
        wait("alert fired and payment switched", lambda: active(1), 180)
        switched = time.time()
        wait("pre-alert DEBUG logs in main Loki",
             lambda: log_count('{service_name="payment", capture="pre-alert"}',
                               switched - 600, switched + 10), 90)
        wait("live DEBUG logs in main Loki",
             lambda: log_count('{service_name="payment"} | detected_level="debug" | capture=""',
                               switched + 5, time.time()), 90)
        wait("pre-alert traces copied",
             lambda: metric("incident_mode_trace_backfill_traces_total"), 120)
        wait("payment traces from before the failure in main Tempo",
             lambda: trace_count(broke - WARMUP, broke), 90)
    finally:
        failure("off")
    wait("payment reverted to normal", lambda: active(0), 300)
    panels()
    print(f"\nGrafana: {GRAFANA}/d/incident-mode-overview (password in .env.local)")


if __name__ == "__main__":
    main()
