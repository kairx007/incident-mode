"""HTTP API: signed Grafana webhooks, token-protected override, metrics, health."""

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .apply import apply_modes
from .controller import Controller
from .grafana import Annotations
from .state import Outcome, StateMachine

SIGNATURE_HEADER = "X-Grafana-Alerting-Signature"
TIMESTAMP_HEADER = "X-Grafana-Alerting-Timestamp"
MAX_AGE = 300
MAX_BODY = 1024 * 1024
# Service names end up in config files and metric labels.
SERVICE = re.compile(r"[A-Za-z0-9_.-]{1,100}")

log = logging.getLogger(__name__)


def valid_signature(secret: str, body: bytes, signature: str, timestamp: str) -> bool:
    """Grafana signs "<unix seconds>:<body>" with HMAC-SHA256, hex encoded."""
    if not re.fullmatch(r"[0-9]{1,12}", timestamp):
        return False
    if abs(time.time() - int(timestamp)) > MAX_AGE:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b":" + body, hashlib.sha256)
    return hmac.compare_digest(expected.hexdigest().encode(), signature.encode())


def handle_alerts(controller: Controller, payload: dict) -> list[dict]:
    alerts = payload["alerts"]
    results = []
    # Resolved first, so they free places under the cap for firing ones.
    for alert in sorted(alerts, key=lambda a: a["status"] != "resolved"):
        labels = alert["labels"]
        service = labels.get("service_name") or labels.get("service")
        status, fingerprint = alert["status"], alert.get("fingerprint")
        if (
            not isinstance(service, str)
            or not SERVICE.fullmatch(service)
            or not isinstance(fingerprint, str)
            or status not in ("firing", "resolved")
        ):
            log.warning("ignored alert: status=%r service=%r", status, service)
            continue
        action = controller.fire if status == "firing" else controller.resolve
        outcome = action(service, fingerprint)
        log.info("alert %s for %s: %s", status, service, outcome)
        results.append({"service": service, "outcome": outcome})
    return results


def make_server(address, controller, webhook_secret, override_token, healthy=lambda: True):
    if not webhook_secret or not override_token:
        raise ValueError("webhook secret and override token must not be empty")

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args):
            log.debug(*args)

        def _reply(self, status, body, content_type="application/json"):
            data = (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/healthz":
                ok = healthy()
                self._reply(200 if ok else 503, {"ok": ok})
            elif self.path == "/metrics":
                self._reply(200, controller.metrics(), "text/plain; version=0.0.4")
            elif self.path == "/override":
                if self._authorised():
                    self._reply(200, controller.machine.active())
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/webhook":
                return self._override(activate=True)
            length = self.headers.get("Content-Length", "")
            if not length.isdigit() or int(length) > MAX_BODY:
                return self._reply(413, {"error": "missing or too large Content-Length"})
            body = self.rfile.read(int(length))
            if not valid_signature(
                webhook_secret,
                body,
                self.headers.get(SIGNATURE_HEADER, ""),
                self.headers.get(TIMESTAMP_HEADER, ""),
            ):
                return self._reply(401, {"error": "bad signature"})
            try:
                results = handle_alerts(controller, json.loads(body))
            except (ValueError, KeyError, TypeError, AttributeError):
                return self._reply(400, {"error": "not an alert webhook payload"})
            self._reply(200, {"results": results})

        def do_DELETE(self):
            self._override(activate=False)

        def _authorised(self):
            given = self.headers.get("Authorization", "")
            if hmac.compare_digest(given.encode(), f"Bearer {override_token}".encode()):
                return True
            self._reply(401, {"error": "bad token"})
            return False

        def _override(self, activate):
            prefix, _, service = self.path.rpartition("/")
            if prefix != "/override" or not SERVICE.fullmatch(service):
                return self._reply(404, {"error": "not found"})
            if not self._authorised():
                return
            if activate:
                outcome = controller.fire(service, "manual")
            else:
                outcome = controller.deactivate(service)
            refused = outcome in (Outcome.COOLDOWN, Outcome.CAP_REACHED)
            self._reply(409 if refused else 200, {"service": service, "outcome": outcome})

    return ThreadingHTTPServer(address, Handler)


def main() -> None:
    env = os.environ
    logging.basicConfig(level=env.get("LOG_LEVEL", "INFO"), format="%(levelname)s %(message)s")
    data = Path(env.get("DATA_DIR", "/data"))
    machine = StateMachine(
        data / "state.json",
        ttl=float(env.get("TTL_SECONDS", 900)),
        cooldown=float(env.get("COOLDOWN_SECONDS", 300)),
        max_active=int(env.get("MAX_ACTIVE", 2)),
    )
    annotations = None
    token = env.get("GRAFANA_TOKEN", "")
    token_file = env.get("GRAFANA_TOKEN_FILE")
    if not token and token_file and Path(token_file).exists():
        token = Path(token_file).read_text().strip()
    if token:
        url = env.get("GRAFANA_URL", "http://grafana:3000")
        annotations = Annotations(url, token)
    else:
        log.warning("no Grafana token: annotations are off")
    data.mkdir(parents=True, exist_ok=True)
    controller = Controller(machine, data / "applied.json", apply_modes, annotations)
    worker = threading.Thread(target=controller.run, args=(threading.Event(),), daemon=True)
    server = make_server(
        ("0.0.0.0", int(env.get("PORT", 8080))),
        controller,
        env.get("WEBHOOK_SECRET", ""),
        env.get("OVERRIDE_TOKEN", ""),
        healthy=worker.is_alive,
    )
    worker.start()
    server.serve_forever()


if __name__ == "__main__":
    main()
