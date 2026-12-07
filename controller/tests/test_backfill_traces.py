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
import backfill_traces as b  # noqa: E402

ALERT = 1_800_000_000


def trace(*span_ids):
    spans = b"".join(b._message(2, b._message(2, s) + b"\x30\x02") for s in span_ids)
    resource = b._message(1, b"x" * 200)  # long enough for a two-byte length
    return b._message(1, resource + b._message(2, spans))


class FakeTempo:
    def __init__(self, buffer):
        self.buffer, self.main, self.posts, self.queries = buffer, {}, [], []

    def __call__(self, request):
        url = urllib.parse.urlparse(request.full_url)
        if url.path == "/v1/traces":
            self.posts.append(request.data)
            return b""
        if url.path == "/api/search":
            self.queries.append(dict(urllib.parse.parse_qsl(url.query)))
            return json.dumps({"traces": [
                {"traceID": t, "startTimeUnixNano": str(i)}
                for i, t in enumerate(self.buffer)]}).encode()
        store = self.main if url.netloc == "tempo:3200" else self.buffer
        return store.get(url.path.rsplit("/", 1)[1])


class BackfillTest(unittest.TestCase):
    def setUp(self):
        b.METRICS.clear()
        self.tempo = FakeTempo({"old": trace(b"a", b"b"), "new": trace(b"c")})
        patcher = mock.patch.object(b, "_http", self.tempo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_posts_unchanged_newest_first(self):
        result = b.backfill_traces("payment", ALERT)
        self.assertEqual((result.status, result.copied, result.spans), ("ok", 2, 3))
        self.assertEqual(self.tempo.posts, [trace(b"c"), trace(b"a", b"b")])
        query = self.tempo.queries[0]
        self.assertEqual((query["start"], query["end"]), (str(ALERT - 600), str(ALERT)))
        self.assertIn('resource.service.name="payment"', query["q"])

    def test_only_missing_spans_are_posted(self):
        self.tempo.main = {"old": trace(b"a"), "new": trace(b"c")}
        result = b.backfill_traces("payment", ALERT)
        self.assertEqual((result.copied, result.spans), (1, 1))
        self.assertEqual(self.tempo.posts, [trace(b"b")])

    def test_size_and_count_limits(self):
        result = b.backfill_traces("payment", ALERT, max_bytes=len(trace(b"c")))
        self.assertEqual((result.copied, result.truncated), (1, True))
        with mock.patch.object(b, "MAX_TRACES", 1):
            self.assertTrue(b.backfill_traces("payment", ALERT).truncated)

    def test_concurrent_run_is_skipped(self):
        b._running.add("payment")
        self.addCleanup(b._running.discard, "payment")
        self.assertEqual(b.backfill_traces("payment", ALERT).status, "already_running")
        self.assertEqual(self.tempo.queries, [])

    def test_failure_is_counted_and_releases_service(self):
        with mock.patch.object(b, "_http", side_effect=OSError("down")), \
                self.assertLogs(b.log):
            self.assertEqual(b.backfill_traces("payment", ALERT).status, "failed")
        self.assertIn("incident_mode_trace_backfill_failures_total 1\n", b.metrics_text())
        self.assertEqual(b.backfill_traces("payment", ALERT).status, "ok")

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            b.backfill_traces("payment", datetime(2026, 12, 7))


class RetryTest(unittest.TestCase):
    def call(self, code):
        def error(*_a, **_k):
            raise urllib.error.HTTPError("http://x", code, "no", {}, io.BytesIO(b""))

        with mock.patch("urllib.request.urlopen", side_effect=error) as opened, \
                mock.patch("time.sleep"):
            try:
                self.assertIsNone(b._http(b.urllib.request.Request("http://x")))
            except RuntimeError:
                pass
        return opened.call_count

    def test_retries_server_errors_only(self):
        self.assertEqual([self.call(c) for c in (503, 400, 404)], [b.ATTEMPTS, 1, 1])


if __name__ == "__main__":
    unittest.main()
