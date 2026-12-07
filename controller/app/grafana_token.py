"""One-shot setup: make sure the controller has a working annotation token.

Creates the `incident-mode` service account (Editor) with the Grafana admin
password and writes a token to GRAFANA_TOKEN_FILE. Safe to run on every start.
"""

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

NAME = "incident-mode"


def call(url, auth, body=None):
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": auth, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def ensure_token(url: str, password: str, path: Path) -> bool:
    """Return True if a new token was written."""
    if path.exists():
        try:
            call(f"{url}/api/annotations?limit=1", f"Bearer {path.read_text().strip()}")
            return False
        except urllib.error.HTTPError as error:
            if error.code != 401:  # only a rejected token is replaced
                raise
    admin = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
    found = call(f"{url}/api/serviceaccounts/search?query={NAME}", admin)["serviceAccounts"]
    ids = [a["id"] for a in found if a["name"] == NAME]
    account = ids[0] if ids else call(
        f"{url}/api/serviceaccounts", admin, {"name": NAME, "role": "Editor"})["id"]
    key = call(
        f"{url}/api/serviceaccounts/{account}/tokens",
        admin,
        {"name": f"controller-{time.time_ns()}"},
    )["key"]
    path.touch(mode=0o600)
    path.write_text(key)
    return True


def main() -> None:
    env = os.environ
    created = ensure_token(
        env.get("GRAFANA_URL", "http://grafana:3000"),
        env["GRAFANA_ADMIN_PASSWORD"],
        Path(env["GRAFANA_TOKEN_FILE"]),
    )
    print("created a Grafana token" if created else "Grafana token already works")


if __name__ == "__main__":
    main()
