"""Copy a service's pre-alert DEBUG logs from the buffer Loki into the main Loki.

OTLP severity lands in Loki as structured metadata. `severity_text` and
`severity_number` are each optional, but Loki 3.7 derives `detected_level` from
either one, so that is what we filter on.

Safe to call again: lines already in the main Loki are skipped, so retries,
repeated alerts and controller restarts do not copy anything twice.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

BUFFER_URL = "http://loki-buffer:3100"
MAIN_URL = "http://loki:3100"
WINDOW_SECONDS = 600
MAX_BYTES = 5 * 1024 * 1024  # log line + metadata bytes per run; newest are kept
PAGE_SIZE = 1000
BATCH_BYTES = 1024 * 1024
ATTEMPTS = 3
TIMEOUT = 10

log = logging.getLogger(__name__)
METRICS = Counter()
_NAMES = ("runs", "failures", "lines", "bytes", "truncated", "skipped_concurrent")
_running = set()
_lock = threading.Lock()


@dataclass
class Result:
    status: str  # "ok", "failed" or "already_running"
    copied: int = 0
    truncated: bool = False
    error: str = ""


def metrics_text():
    """Counters in Prometheus text format, for the controller's /metrics."""
    return "".join(
        f"# TYPE incident_mode_log_backfill_{n}_total counter\n"
        f"incident_mode_log_backfill_{n}_total {METRICS[n]}\n"
        for n in _NAMES
    )


def _http(request):
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode(errors="replace")
            if (e.code < 500 and e.code != 429) or attempt == ATTEMPTS:
                raise RuntimeError(f"HTTP {e.code} from {request.full_url}: {detail}") from e
        except OSError:
            if attempt == ATTEMPTS:
                raise
        time.sleep(2 ** (attempt - 1))


def _query(base, selector, start_ns, end_ns):
    """Yield (labels, ts_ns, line, metadata) newest first, across all pages."""
    seen = set()  # keys at the page boundary are returned twice
    end = end_ns
    while end > start_ns:
        params = urllib.parse.urlencode({
            "query": selector, "start": start_ns, "end": end,
            "limit": PAGE_SIZE, "direction": "backward",
        })
        body = _http(urllib.request.Request(
            f"{base}/loki/api/v1/query_range?{params}",
            headers={"X-Loki-Response-Encoding-Flags": "categorize-labels"},
        ))
        page = []
        for stream in json.loads(body)["data"]["result"]:
            labels = tuple(sorted(stream["stream"].items()))
            for value in stream["values"]:
                extra = value[2] if len(value) > 2 else {}
                page.append((labels, int(value[0]), value[1], extra.get("structuredMetadata", {})))
        page.sort(key=lambda e: e[1], reverse=True)
        fresh = [e for e in page if e[:3] not in seen]
        seen.update(e[:3] for e in fresh)
        yield from fresh
        if len(page) < PAGE_SIZE:
            return
        oldest = page[-1][1]
        # end is exclusive: re-read the oldest timestamp unless that adds nothing.
        end = oldest + 1 if fresh else oldest


def _push(base, entries):
    streams = {}
    for labels, ts, line, metadata in entries:
        streams.setdefault(labels, []).append([str(ts), line, metadata])
    payload = {"streams": [{"stream": dict(k), "values": v} for k, v in streams.items()]}
    _http(urllib.request.Request(
        f"{base}/loki/api/v1/push",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    ))


def _size(entry):
    return len(entry[2].encode()) + sum(len(k) + len(str(v).encode()) for k, v in entry[3].items())


def backfill_logs(service, alert_time, *, buffer_url=BUFFER_URL, main_url=MAIN_URL,
                  max_bytes=MAX_BYTES):
    """Copy `service`'s DEBUG lines from the 10 minutes before `alert_time`.

    `alert_time` is a timezone-aware datetime or Unix seconds. Blocks while it
    runs; errors are reported in the Result rather than raised.
    """
    if isinstance(alert_time, datetime):
        if alert_time.tzinfo is None:
            raise ValueError("alert_time must be timezone-aware")
        alert_time = alert_time.timestamp()
    with _lock:
        if service in _running:
            METRICS["skipped_concurrent"] += 1
            return Result("already_running")
        _running.add(service)
    result = Result("ok")
    try:
        METRICS["runs"] += 1
        end = int(alert_time * 1e9)
        start = end - WINDOW_SECONDS * 10**9
        name = json.dumps(service)
        done = {e[:3] for e in _query(
            main_url, f'{{service_name={name}, capture="pre-alert"}}', start, end)}
        todo, total = [], 0
        for labels, ts, line, metadata in _query(
                buffer_url, f'{{service_name={name}}} | detected_level="debug"', start, end):
            entry = (tuple(sorted({**dict(labels), "capture": "pre-alert"}.items())),
                     ts, line, metadata)
            total += _size(entry)
            if total > max_bytes:
                result.truncated = True
                METRICS["truncated"] += 1
                break
            if entry[:3] not in done:
                todo.append(entry)
        todo.reverse()  # oldest first
        batch, size = [], 0
        for i, entry in enumerate(todo):
            batch.append(entry)
            size += _size(entry)
            if size >= BATCH_BYTES or i == len(todo) - 1:
                _push(main_url, batch)
                result.copied += len(batch)
                METRICS["lines"] += len(batch)
                METRICS["bytes"] += size
                batch, size = [], 0
    except Exception as e:  # a failed backfill must never break the incident switch
        METRICS["failures"] += 1
        result.status, result.error = "failed", str(e)
        log.exception("log backfill failed for %s", service)
    finally:
        with _lock:
            _running.discard(service)
    return result
