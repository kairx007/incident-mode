"""Which services are in Incident Mode, and the safety rails around that.

No network or config rendering here. Every operation returns the switches it
caused; the caller applies them (render, reload, annotate, count).

Rails:
- TTL: a service reverts after `ttl` seconds. Repeat alerts do not extend it.
- Resolve: a service reverts once all of its firing alerts have resolved.
- Cooldown: after any revert, the service cannot switch on for `cooldown` seconds.
- Cap: at most `max_active` services at once. Rejected requests are not queued;
  the next repeat of the alert tries again.

State is saved to a JSON file before an operation returns, so TTL and cooldown
(wall-clock timestamps) survive a restart. Call `tick()` on startup and then
periodically to revert expired services.
"""

import json
import os
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class Outcome(StrEnum):
    ACTIVATED = "activated"
    ALREADY_ACTIVE = "already_active"
    COOLDOWN = "cooldown"
    CAP_REACHED = "cap_reached"
    DEACTIVATED = "deactivated"
    STILL_FIRING = "still_firing"
    NOT_ACTIVE = "not_active"


class Reason(StrEnum):
    ALERT = "alert"
    RESOLVED = "resolved"
    TTL = "ttl"
    MANUAL = "manual"


@dataclass(frozen=True)
class Switch:
    service: str
    active: bool
    reason: Reason
    at: float
    since: float  # when this incident started, for backfill and annotations


@dataclass(frozen=True)
class Result:
    outcome: Outcome | None  # None for tick()
    switches: tuple[Switch, ...] = ()


class StateError(Exception):
    """The state file exists but cannot be understood."""


class StateMachine:
    def __init__(
        self,
        path: str | Path,
        *,
        ttl: float = 900,
        cooldown: float = 300,
        max_active: int = 2,
        clock: Callable[[], float] = time.time,
    ):
        if ttl <= 0 or cooldown < 0 or max_active < 1:
            raise ValueError("need ttl > 0, cooldown >= 0 and max_active >= 1")
        self.path = Path(path)
        self.ttl = ttl
        self.cooldown = cooldown
        self.max_active = max_active
        self._clock = clock
        self._lock = threading.Lock()
        self._state = self._load()

    def fire(self, service: str, alert: str) -> Result:
        """An alert is firing. `alert` identifies it, e.g. Grafana's fingerprint."""

        def op(state, now):
            entry = state["active"].get(service)
            if entry:
                if alert not in entry["alerts"]:
                    entry["alerts"].append(alert)
                return Outcome.ALREADY_ACTIVE, []
            if service in state["cooldowns"]:
                return Outcome.COOLDOWN, []
            if len(state["active"]) >= self.max_active:
                return Outcome.CAP_REACHED, []
            state["active"][service] = {
                "since": now,
                "expires_at": now + self.ttl,
                "alerts": [alert],
            }
            return Outcome.ACTIVATED, [Switch(service, True, Reason.ALERT, now, now)]

        return self._apply(op)

    def resolve(self, service: str, alert: str) -> Result:
        def op(state, now):
            entry = state["active"].get(service)
            if not entry:
                return Outcome.NOT_ACTIVE, []
            if alert not in entry["alerts"]:
                return Outcome.STILL_FIRING, []
            entry["alerts"].remove(alert)
            if entry["alerts"]:
                return Outcome.STILL_FIRING, []
            return Outcome.DEACTIVATED, [self._revert(state, service, Reason.RESOLVED, now)]

        return self._apply(op)

    def deactivate(self, service: str) -> Result:
        """Manual override: revert now, whatever is still firing."""

        def op(state, now):
            if service not in state["active"]:
                return Outcome.NOT_ACTIVE, []
            return Outcome.DEACTIVATED, [self._revert(state, service, Reason.MANUAL, now)]

        return self._apply(op)

    def tick(self) -> Result:
        return self._apply(lambda state, now: (None, []))

    def active(self) -> dict[str, dict]:
        """Services currently switched on. May include expired ones until tick()."""
        with self._lock:
            return deepcopy(self._state["active"])

    def _revert(self, state, service, reason, now) -> Switch:
        entry = state["active"].pop(service)
        # A TTL revert noticed late (e.g. after downtime) counts from the expiry.
        ended = entry["expires_at"] if reason is Reason.TTL else now
        if ended + self.cooldown > now:
            state["cooldowns"][service] = ended + self.cooldown
        return Switch(service, False, reason, now, entry["since"])

    def _apply(self, op) -> Result:
        with self._lock:
            now = self._clock()
            state = deepcopy(self._state)
            switches = [
                self._revert(state, service, Reason.TTL, now)
                for service, entry in list(state["active"].items())
                if entry["expires_at"] <= now
            ]
            state["cooldowns"] = {s: t for s, t in state["cooldowns"].items() if t > now}
            outcome, new = op(state, now)
            if state != self._state:
                self._save(state)  # if this raises, nothing has changed
                self._state = state
            return Result(outcome, (*switches, *new))

    def _load(self) -> dict:
        try:
            text = self.path.read_text()
        except FileNotFoundError:
            return {"active": {}, "cooldowns": {}}
        try:
            data = json.loads(text)
            return {
                "active": {
                    str(s): {
                        "since": float(e["since"]),
                        "expires_at": float(e["expires_at"]),
                        "alerts": [str(a) for a in e["alerts"]],
                    }
                    for s, e in data["active"].items()
                },
                "cooldowns": {str(s): float(t) for s, t in data["cooldowns"].items()},
            }
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise StateError(f"unreadable state file {self.path}: {error}") from error

    def _save(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
