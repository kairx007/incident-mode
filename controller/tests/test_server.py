import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from app.controller import Controller
from app.server import SIGNATURE_HEADER, TIMESTAMP_HEADER, make_server
from app.state import StateMachine


class World:
    def __init__(self, path):
        self.path = path
        self.now = 1000.0
        self.applied, self.backfills, self.notes = [], [], []
        self.trace_backfills, self.delays = [], []
        self.fail_apply = False
        self.controller = self.build()

    def build(self):
        machine = StateMachine(self.path / "state.json", clock=lambda: self.now)
        return Controller(
            machine,
            self.path / "applied.json",
            self.apply,
            self,
            backfill=lambda service, end: self.backfills.append((service, end)),
            trace_backfill=lambda service, end: self.trace_backfills.append((service, end)),
            schedule=self.schedule,
            clock=lambda: self.now,
        )

    def schedule(self, delay, fn):
        self.delays.append(delay)
        fn()

    def apply(self, services):
        if self.fail_apply:
            raise RuntimeError("reload failed")
        self.applied.append(set(services))

    def start(self, service, at):
        self.notes.append(("start", service))
        return 7

    def end(self, annotation_id, service, at, reason):
        self.notes.append(("end", annotation_id, reason))


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_backfill_ends_after_the_apply_succeeds_not_at_the_alert(world):
    world.fail_apply = True
    world.controller.fire("payment", "a")
    world.controller.reconcile()
    assert world.backfills == [] and world.notes == []
    assert 'incident_mode_apply_failures_total 1' in world.controller.metrics()

    world.fail_apply = False
    world.now += 30
    world.controller.reconcile()
    assert world.applied == [{"payment"}]
    assert world.backfills == [("payment", 1035)]
    world.controller.reconcile()
    assert len(world.applied) == 1 and len(world.backfills) == 1


def test_traces_are_backfilled_twice_over_the_same_window(world):
    world.controller.fire("payment", "a")
    world.controller.reconcile()
    assert world.backfills == [("payment", 1005)]
    assert world.trace_backfills == [("payment", 1005)] * 2
    assert world.delays == [10, 10, 60]
    text = world.controller.metrics()
    assert "incident_mode_log_backfill_runs_total" in text
    assert "incident_mode_trace_backfill_runs_total" in text


def test_revert_applies_closes_annotation_and_counts(world):
    world.controller.fire("payment", "a")
    world.controller.reconcile()
    world.now += 900
    world.controller.reconcile()
    assert world.applied[-1] == set()
    assert world.notes == [("start", "payment"), ("end", 7, "ttl")]
    text = world.controller.metrics()
    assert 'incident_mode_active{service="payment"} 0' in text
    assert 'incident_mode_switches_total{service="payment",direction="on"} 1' in text
    assert 'incident_mode_switches_total{service="payment",direction="off"} 1' in text


def test_restart_reapplies_with_the_original_switch_time(world):
    world.controller.fire("payment", "a")
    world.controller.reconcile()
    world.now += 100
    restarted = world.build()
    restarted.reconcile()
    assert world.applied == [{"payment"}, {"payment"}]
    assert world.backfills == [("payment", 1005), ("payment", 1005)]
    assert world.notes == [("start", "payment")]
    assert 'incident_mode_active{service="payment"} 1' in restarted.metrics()


@pytest.fixture
def api(world):
    server = make_server(("127.0.0.1", 0), world.controller, "secret", "token")
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, method="GET", body=None, headers=None):
        url = f"http://127.0.0.1:{server.server_port}{path}"
        request = urllib.request.Request(url, body, headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    yield call
    server.shutdown()
    server.server_close()


def signed(payload, secret="secret", age=0):
    body = json.dumps(payload).encode()
    ts = str(int(time.time()) - age)
    digest = hmac.new(secret.encode(), f"{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return {"body": body, "headers": {SIGNATURE_HEADER: digest, TIMESTAMP_HEADER: ts}}


def alert(status, service="payment"):
    return {"status": status, "fingerprint": "f1", "labels": {"service_name": service}}


def test_webhook_firing_and_resolved(api, world):
    status, body = api("/webhook", "POST", **signed({"alerts": [alert("firing")]}))
    assert status == 200 and json.loads(body)["results"][0]["outcome"] == "activated"
    status, body = api("/webhook", "POST", **signed({"alerts": [alert("resolved")]}))
    assert status == 200 and json.loads(body)["results"][0]["outcome"] == "deactivated"


@pytest.mark.parametrize("bad", [{"secret": "wrong"}, {"age": 301}])
def test_webhook_rejects_bad_or_old_signature(api, world, bad):
    assert api("/webhook", "POST", **signed({"alerts": [alert("firing")]}, **bad))[0] == 401
    assert api("/webhook", "POST", b"{}")[0] == 401
    assert world.controller.machine.active() == {}


def test_webhook_bad_payload_and_unsafe_service_name(api, world):
    assert api("/webhook", "POST", **signed([]))[0] == 400
    assert api("/webhook", "POST", **signed({"alerts": [alert("firing", 'a"}\n')]}))[0] == 200
    assert world.controller.machine.active() == {}


def test_override_needs_token_and_reports_refusal(api):
    auth = {"headers": {"Authorization": "Bearer token"}}
    assert api("/override/payment", "POST")[0] == 401
    assert api("/override/payment", "DELETE")[0] == 401
    assert api("/override")[0] == 401
    assert api("/override/payment", "POST", **auth)[0] == 200
    assert "payment" in api("/override", **auth)[1]
    assert api("/override/payment", "DELETE", **auth)[0] == 200
    assert api("/override/payment", "POST", **auth)[0] == 409
    assert api("/healthz")[0] == 200
    assert api("/metrics")[0] == 200


def test_secrets_are_required(world):
    with pytest.raises(ValueError):
        make_server(("127.0.0.1", 0), world.controller, "", "token")
