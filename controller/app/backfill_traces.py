"""Copy a service's pre-alert traces from the buffer Tempo into the main Tempo.

The protobuf from the buffer's `/api/traces/{id}` has the same wire format as an
OTLP export request, so it is posted to `/v1/traces` as is (see issue #5). Whole
traces are copied, including the spans of other services.

Safe to call again: spans the main Tempo already has are left out. That matters
because Tempo hides repeats in trace-by-id but can count them in search results.
"""
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

BUFFER_URL = "http://tempo-buffer:3200"
MAIN_URL = "http://tempo:3200"
OTLP_URL = "http://tempo:4318"
WINDOW_SECONDS = 600
MAX_BYTES = 5 * 1024 * 1024  # trace protobuf bytes per run; newest are kept
MAX_TRACES = 500
ATTEMPTS = 3
TIMEOUT = 10

log = logging.getLogger(__name__)
METRICS = Counter()
_NAMES = ("runs", "failures", "traces", "spans", "bytes", "truncated", "skipped_concurrent")
_running = set()
_lock = threading.Lock()


@dataclass
class Result:
    status: str  # "ok", "failed" or "already_running"
    copied: int = 0  # traces
    spans: int = 0
    truncated: bool = False
    error: str = ""


def metrics_text():
    """Counters in Prometheus text format, for the controller's /metrics."""
    return "".join(
        f"# TYPE incident_mode_trace_backfill_{n}_total counter\n"
        f"incident_mode_trace_backfill_{n}_total {METRICS[n]}\n"
        for n in _NAMES
    )


def _http(request):
    """Return the response body, or None for 404."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode(errors="replace")
            e.close()
            if e.code == 404:
                return None
            if (e.code < 500 and e.code != 429) or attempt == ATTEMPTS:
                raise RuntimeError(f"HTTP {e.code} from {request.full_url}: {detail}") from e
        except OSError:
            if attempt == ATTEMPTS:
                raise
        time.sleep(2 ** (attempt - 1))


# Just enough protobuf to drop spans without needing the OTLP schema library.
def _varint(data, i):
    value = shift = 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, i
        shift += 7


def _fields(data):
    """Yield (field number, value, raw bytes including the tag)."""
    i = 0
    while i < len(data):
        start = i
        tag, i = _varint(data, i)
        wire = tag & 7
        if wire == 0:
            value, i = _varint(data, i)
        else:
            if wire == 2:
                size, i = _varint(data, i)
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
            else:
                raise ValueError(f"unsupported protobuf wire type {wire}")
            value, i = data[i:i + size], i + size
            if len(value) != size:
                raise ValueError("truncated protobuf")
        yield tag >> 3, value, data[start:i]


def _message(number, body):
    out = bytearray()
    for n in (number << 3 | 2, len(body)):
        while n > 0x7F:
            out.append(n & 0x7F | 0x80)
            n >>= 7
        out.append(n)
    return bytes(out) + body


def _filter(data, known, depth=0):
    """Remove spans in `known`. Returns (bytes, keys of the spans kept).

    Levels: export request.1 > ResourceSpans.2 > ScopeSpans.2 > Span.
    """
    child = 1 if depth == 0 else 2
    out, kept = [], []
    for number, value, raw in _fields(data):
        if number != child:
            out.append(raw)
        elif depth == 2:
            span = {n: v for n, v, _ in _fields(value)}
            key = (span.get(2), span.get(6, 0))  # span_id, kind
            if key not in known:
                out.append(raw)
                kept.append(key)
        else:
            body, keys = _filter(value, known, depth + 1)
            if keys:
                out.append(_message(number, body))
                kept += keys
    return b"".join(out), kept


def _trace(base, trace_id):
    return _http(urllib.request.Request(
        f"{base}/api/traces/{trace_id}", headers={"Accept": "application/protobuf"}))


def _search(base, service, start, end, limit):
    """Trace IDs with a span from `service`, newest first."""
    params = urllib.parse.urlencode({
        "q": f"{{resource.service.name={json.dumps(service)}}} with (most_recent=true)",
        "start": start, "end": end, "limit": limit,
    })
    body = _http(urllib.request.Request(f"{base}/api/search?{params}"))
    if body is None:
        raise RuntimeError(f"no search API at {base}")
    traces = json.loads(body).get("traces", [])
    traces.sort(key=lambda t: int(t.get("startTimeUnixNano", 0)), reverse=True)
    return [t["traceID"] for t in traces]


def backfill_traces(service, alert_time, *, buffer_url=BUFFER_URL, main_url=MAIN_URL,
                    otlp_url=OTLP_URL, max_bytes=MAX_BYTES):
    """Copy traces involving `service` from the 10 minutes before `alert_time`.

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
        end = math.ceil(alert_time)
        ids = _search(buffer_url, service, end - WINDOW_SECONDS, end, MAX_TRACES + 1)
        truncated = len(ids) > MAX_TRACES
        total = 0
        for trace_id in ids[:MAX_TRACES]:
            data = _trace(buffer_url, trace_id)
            if data is None:  # expired since the search
                continue
            total += len(data)
            if total > max_bytes:
                truncated = True
                break
            existing = _trace(main_url, trace_id)
            known = set(_filter(existing, set())[1]) if existing else set()
            body, kept = _filter(data, known)
            if not kept:
                continue
            if _http(urllib.request.Request(
                    f"{otlp_url}/v1/traces", data=body,
                    headers={"Content-Type": "application/x-protobuf"})) is None:
                raise RuntimeError(f"no OTLP endpoint at {otlp_url}")
            result.copied += 1
            result.spans += len(kept)
            METRICS["traces"] += 1
            METRICS["spans"] += len(kept)
            METRICS["bytes"] += len(body)
        if truncated:
            result.truncated = True
            METRICS["truncated"] += 1
    except Exception as e:  # a failed backfill must never break the incident switch
        METRICS["failures"] += 1
        result.status, result.error = "failed", str(e)
        log.exception("trace backfill failed for %s", service)
    finally:
        with _lock:
            _running.discard(service)
    return result
