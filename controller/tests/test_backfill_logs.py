import io
import json
import sys
import unittest
import urllib.error
import urllib.parse
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import backfill_logs as b  # noqa: E402

ALERT = 1_800_000_000
NS = 10**9


class FakeLoki:
    """Replaces _http: serves paged queries and stores pushes."""

    def __init__(self, buffer):
        self.buffer, self.main, self.queries = buffer, [], []

    def __call__(self, request):
        url = urllib.parse.urlparse(request.full_url)
        if url.path.endswith("push"):
            for s in json.loads(request.data)["streams"]:
                self.main += [(s["stream"], int(v[0]), v[1], v[2]) for v in s["values"]]
            return b""
        q = dict(urllib.parse.parse_qsl(url.query))
        self.queries.append((url.netloc, q["query"]))
        rows = self.main if url.netloc == "loki:3100" else self.buffer
        rows = sorted((r for r in rows if int(q["start"]) <= r[1] < int(q["end"])),
                      key=lambda r: -r[1])[:int(q["limit"])]
        return json.dumps({"data": {"result": [
            {"stream": r[0], "values": [[str(r[1]), r[2], {"structuredMetadata": r[3]}]]}
            for r in rows]}}).encode()


def row(seconds_before, line):
    return ({"service_name": "payment"}, (ALERT - seconds_before) * NS, line,
            {"detected_level": "debug"})


class BackfillTest(unittest.TestCase):
    def setUp(self):
        b.METRICS.clear()
        self.loki = FakeLoki([row(i, f"line {i}") for i in range(1, 8)])
        patcher = mock.patch.object(b, "_http", self.loki)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_copies_all_pages_tagged_with_metadata(self):
        self.loki.buffer.append(row(601, "too old"))
        with mock.patch.object(b, "PAGE_SIZE", 3):
            result = b.backfill_logs("payment", ALERT)
        self.assertEqual((result.status, result.copied), ("ok", 7))
        self.assertEqual([r[2] for r in self.loki.main], [f"line {i}" for i in range(7, 0, -1)])
        self.assertEqual(self.loki.main[0][0]["capture"], "pre-alert")
        self.assertEqual(self.loki.main[0][3], {"detected_level": "debug"})
        self.assertIn(("loki-buffer:3100",
                       '{service_name="payment"} | detected_level="debug"'), self.loki.queries)

    def test_second_run_copies_nothing(self):
        b.backfill_logs("payment", ALERT)
        self.assertEqual(b.backfill_logs("payment", ALERT).copied, 0)
        self.assertEqual(len(self.loki.main), 7)

    def test_size_limit_keeps_newest(self):
        one = b._size(row(1, "line 1"))
        result = b.backfill_logs("payment", ALERT, max_bytes=2 * one)
        self.assertTrue(result.truncated)
        self.assertEqual([r[2] for r in self.loki.main], ["line 2", "line 1"])

    def test_concurrent_run_is_skipped(self):
        b._running.add("payment")
        self.addCleanup(b._running.discard, "payment")
        self.assertEqual(b.backfill_logs("payment", ALERT).status, "already_running")
        self.assertEqual(self.loki.queries, [])

    def test_failure_is_counted_and_releases_service(self):
        with mock.patch.object(b, "_http", side_effect=OSError("down")), \
                self.assertLogs(b.log):
            self.assertEqual(b.backfill_logs("payment", ALERT).status, "failed")
        self.assertIn("incident_mode_log_backfill_failures_total 1\n", b.metrics_text())
        self.assertEqual(b.backfill_logs("payment", ALERT).status, "ok")

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            b.backfill_logs("payment", datetime(2026, 12, 7))


class RetryTest(unittest.TestCase):
    def call(self, code):
        def error(*_a, **_k):
            raise urllib.error.HTTPError("http://x", code, "no", {}, io.BytesIO(b""))

        with mock.patch("urllib.request.urlopen", side_effect=error) as opened, \
                mock.patch("time.sleep"), self.assertRaises(RuntimeError):
            b._http(b.urllib.request.Request("http://x"))
        return opened.call_count

    def test_retries_server_errors_only(self):
        self.assertEqual(self.call(503), b.ATTEMPTS)
        self.assertEqual(self.call(400), 1)


if __name__ == "__main__":
    unittest.main()
