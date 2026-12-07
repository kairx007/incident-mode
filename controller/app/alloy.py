"""Render the Alloy config for a set of incident services and reload Alloy.

`apply(services)` is the whole interface: `services` is the complete set that
must be in Incident Mode, every other service is in normal mode. It returns once
Alloy runs the new config, and raises `ApplyError` after putting the previous
config back. Repeating a call is safe.

Standard library only, so it also runs on the host:
`python3 controller/app/alloy.py render [--output FILE] [service ...]`.

Paths default to <repo>/alloy on the host and /alloy in the controller container
(app in /srv/app). ALLOY_TEMPLATE, ALLOY_CONFIG and ALLOY_URL override them.
"""

import argparse
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from pathlib import Path

_ALLOY_DIR = Path(__file__).resolve().parents[2] / "alloy"
TEMPLATE = Path(os.environ.get("ALLOY_TEMPLATE", _ALLOY_DIR / "config.alloy.tmpl"))
CONFIG = Path(os.environ.get("ALLOY_CONFIG", _ALLOY_DIR / "rendered" / "config.alloy"))
URL = os.environ.get("ALLOY_URL", "http://alloy:12345")
TIMEOUT = 30
ATTEMPTS = 4
RETRY_DELAY = 0.5

# Names go into the config text, so nothing that could end a string.
SERVICE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
TRACE_MARKER = "// @incident-trace-policy\n"
LOG_MARKER = "/*@incident-log-condition*/"
HEADER = "// incident-services:"

_lock = threading.Lock()


class ApplyError(Exception):
    """Alloy did not take the new config."""


def render(template: str, services: Iterable[str]) -> str:
    names = sorted(set(services))
    for name in names:
        if not SERVICE.fullmatch(name):
            raise ValueError(f"invalid service name: {name!r}")
    if TRACE_MARKER not in template or LOG_MARKER not in template:
        raise ValueError("template is missing an @incident marker")

    policy = ""
    if names:
        policy = (
            "policy {\n"
            '\t\tname = "incident"\n'
            '\t\ttype = "string_attribute"\n\n'
            "\t\tstring_attribute {\n"
            '\t\t\tkey    = "service.name"\n'
            f"\t\t\tvalues = {json.dumps(names)}\n"
            "\t\t}\n"
            "\t}\n\n\t"
        )
    # Added to the "drop below INFO" rule: do not drop these services' records.
    condition = "".join(f' and resource.attributes["service.name"] != "{n}"' for n in names)
    body = template.replace(TRACE_MARKER, policy + TRACE_MARKER).replace(LOG_MARKER, condition)
    return f"{HEADER} {','.join(names)}\n{body}"


def current_services(config: Path = CONFIG) -> set[str]:
    """The incident services in the rendered file."""
    try:
        first = config.read_text().partition("\n")[0]
    except FileNotFoundError:
        return set()
    if not first.startswith(HEADER):
        return set()
    return {n for n in first.removeprefix(HEADER).strip().split(",") if n}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.chmod(0o644)  # Alloy runs as another user
    os.replace(tmp, path)


def _reload(url: str) -> None:
    request = urllib.request.Request(f"{url}/-/reload", method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT):
            pass
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace").strip()[:2000]
        raise ApplyError(f"reload rejected (HTTP {error.code}): {detail}") from error
    except OSError as error:
        raise ApplyError(f"reload failed: {error}") from error


def _load(url: str, text: str) -> None:
    """Reload until Alloy reports that it runs exactly `text`.

    Through a Docker Desktop bind mount a freshly written file can be missing or
    cut short for a moment, and a cut-short file may still parse. So an accepted
    reload is not enough: compare the hash of what Alloy loaded.
    """
    wanted = f'sha256="{hashlib.sha256(text.encode()).hexdigest()}"'
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(RETRY_DELAY)
        try:
            _reload(url)
            with urllib.request.urlopen(f"{url}/metrics", timeout=TIMEOUT) as response:
                metrics = response.read().decode(errors="replace")
        except ApplyError as error:
            failure = error
        except OSError as error:
            failure = ApplyError(f"cannot read Alloy metrics: {error}")
        else:
            if any(
                line.startswith("alloy_config_hash{") and wanted in line
                for line in metrics.splitlines()
            ):
                return
            failure = ApplyError("Alloy reloaded but runs a different config")
    raise failure


def apply(
    services: Iterable[str],
    *,
    template: Path = TEMPLATE,
    config: Path = CONFIG,
    url: str = URL,
) -> None:
    with _lock:
        new = render(template.read_text(), services)
        previous = config.read_text() if config.exists() else None
        _write(config, new)
        # Reload even if the file is unchanged: Alloy may not have loaded it.
        try:
            _load(url, new)
        except ApplyError as error:
            if previous is None or previous == new:
                raise
            _write(config, previous)
            try:
                _load(url, previous)
            except ApplyError as restore_error:
                raise ApplyError(
                    f"{error}; reloading the previous config also failed: {restore_error}"
                ) from error
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Render the Alloy config without reloading.")
    parser.add_argument("command", choices=["render"])
    parser.add_argument("services", nargs="*", help="default: keep the current ones")
    parser.add_argument("--output", type=Path, default=CONFIG)
    args = parser.parse_args()
    services = args.services or current_services()
    _write(args.output, render(TEMPLATE.read_text(), services))


if __name__ == "__main__":
    main()
