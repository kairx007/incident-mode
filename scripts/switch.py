#!/usr/bin/env python3
"""Switch one service's Incident Mode by hand and watch what main storage ingests.

    ./scripts/switch.py on payment      # full detail
    ./scripts/switch.py off payment     # back to normal
    ./scripts/switch.py watch payment   # spans and log lines per window
    ./scripts/switch.py demo payment    # normal -> incident -> normal, measured

For development and demos without the controller. A running controller owns the
mode and will overwrite a manual switch: use its override API instead.
"""

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from app import alloy  # noqa: E402

ALLOY = "http://127.0.0.1:12345"
LOKI = "http://127.0.0.1:3100"
TEMPO = "http://127.0.0.1:3200"
WINDOW = 30
# Tail sampling waits 10s and batches add a little; skip that after a switch,
# and query each window this long after it ends.
SETTLE = 15


def get(url, **params):
    with urlopen(f"{url}?{urlencode(params)}", timeout=20) as response:
        return json.load(response)


def spans(service, start, end):
    # Not TraceQL metrics: it aligns steps to round times, which skews short windows.
    data = get(
        f"{TEMPO}/api/search",
        q=f'{{resource.service.name="{service}"}}',
        start=start, end=end, limit=1000, spss=1,
    )
    return sum(t["spanSet"]["matched"] for t in data.get("traces", []))


def log_lines(service, start, end):
    data = get(
        f"{LOKI}/loki/api/v1/query",
        query=f'sum by (severity_text) (count_over_time({{service_name="{service}"}}[{end - start}s]))',
        time=end,
    )
    return {
        r["metric"].get("severity_text", "none"): int(r["value"][1])
        for r in data["data"]["result"]
    }


def measure(service, label):
    """Wait one window, then report what main storage holds for it."""
    start = int(time.time())
    time.sleep(WINDOW + SETTLE)
    end = start + WINDOW
    logs = log_lines(service, start, end)
    print(
        f"{label:<9} {spans(service, start, end):>6} {sum(logs.values()):>10} "
        f"{logs.get('debug', 0):>6}",
        flush=True,
    )


def header(service):
    print(f"{service}: ingested into main storage per {WINDOW}s")
    print(f"{'mode':<9} {'spans':>6} {'log lines':>10} {'debug':>6}")


def switch(service, on):
    services = alloy.current_services()
    services = services | {service} if on else services - {service}
    alloy.apply(services, url=ALLOY)
    print(f"-- incident services: {', '.join(sorted(services)) or 'none'}", flush=True)


def mode(service):
    return "incident" if service in alloy.current_services() else "normal"


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=["on", "off", "watch", "demo"])
    parser.add_argument("service")
    args = parser.parse_args()
    service = args.service
    if not alloy.SERVICE.fullmatch(service):
        parser.error("invalid service name")

    try:
        if args.action in ("on", "off"):
            switch(service, args.action == "on")
        elif args.action == "watch":
            header(service)
            while True:
                measure(service, mode(service))
        else:
            switch(service, False)
            time.sleep(SETTLE)
            header(service)
            measure(service, "normal")
            try:
                switch(service, True)
                time.sleep(SETTLE)
                measure(service, "incident")
            finally:
                switch(service, False)
            time.sleep(SETTLE)
            measure(service, "normal")
    except KeyboardInterrupt:
        return 130
    except (alloy.ApplyError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
