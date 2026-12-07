"""One region annotation per incident, through POST/PATCH /api/annotations."""

import json
import urllib.request

TIMEOUT = 5


class Annotations:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.token = token

    def _send(self, method: str, path: str, body: dict) -> dict:
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode(),
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)

    def start(self, service: str, at: float) -> int:
        body = {
            "time": int(at * 1000),
            "tags": ["incident-mode", f"service:{service}"],
            "text": f"Incident Mode ON for {service}",
        }
        return self._send("POST", "/api/annotations", body)["id"]

    def end(self, annotation_id: int, service: str, at: float, reason: str) -> None:
        body = {
            "timeEnd": int(at * 1000),
            "text": f"Incident Mode for {service}, ended: {reason}",
        }
        self._send("PATCH", f"/api/annotations/{annotation_id}", body)
