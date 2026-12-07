"""Keeps Alloy, annotations, metrics and backfill in step with the state machine.

The state machine says what is wanted. The journal (applied.json) says what has
actually been applied. `reconcile()` closes the gap, so a failed apply step is
retried and a restart repeats nothing it should not.
"""

import json
import logging
import os
import threading
import time
from collections import Counter
from pathlib import Path

from .backfill_logs import backfill_logs
from .backfill_logs import metrics_text as log_metrics
from .backfill_traces import backfill_traces
from .backfill_traces import metrics_text as trace_metrics
from .state import StateMachine

# The backfill window ends this long after the apply step succeeds, so DEBUG
# lines written while Alloy was reloading are included.
BACKFILL_MARGIN = 5
# Extra wait before querying, so those lines have reached the buffer Loki.
BACKFILL_SETTLE = 5
# Traces get one more pass this long after the first one finishes, for those
# that were not yet searchable in the buffer Tempo.
TRACE_SECOND_PASS = 60

log = logging.getLogger(__name__)


def _later(delay, fn):
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()


class Controller:
    def __init__(
        self,
        machine: StateMachine,
        journal: str | Path,
        apply,
        annotations=None,
        *,
        backfill=backfill_logs,
        trace_backfill=backfill_traces,
        schedule=_later,
        clock=time.time,
    ):
        self.machine = machine
        self.path = Path(journal)
        self.apply = apply
        self.annotations = annotations
        self.backfill = backfill
        self.trace_backfill = trace_backfill
        self.schedule = schedule
        self.clock = clock
        self.counts = Counter()
        self.wake = threading.Event()
        self._reasons = {}
        self._synced = False
        # service -> {since, switched_at, annotation}
        self.applied = json.loads(self.path.read_text()) if self.path.exists() else {}
        self._seen = set(self.applied)

    def fire(self, service, alert):
        return self._request(self.machine.fire(service, alert))

    def resolve(self, service, alert):
        return self._request(self.machine.resolve(service, alert))

    def deactivate(self, service):
        return self._request(self.machine.deactivate(service))

    def _request(self, result):
        self._note(result)
        self.wake.set()
        return result.outcome

    def _note(self, result):
        for switch in result.switches:
            if not switch.active:
                self._reasons[switch.service] = switch.reason

    def reconcile(self) -> None:
        """Call from one thread only."""
        self._note(self.machine.tick())
        wanted = self.machine.active()
        ended = [
            s for s, e in self.applied.items()
            if s not in wanted or wanted[s]["since"] != e["since"]
        ]
        started = [s for s in wanted if s not in self.applied or s in ended]
        if self._synced and not ended and not started:
            return
        try:
            self.apply(frozenset(wanted))
        except Exception:
            self.counts["apply_failures"] += 1
            self._synced = False
            log.exception("apply step failed, will retry")
            return
        now = self.clock()
        for service in ended:
            entry = self.applied.pop(service)
            self.counts["off", service] += 1
            reason = self._reasons.pop(service, "unknown")
            if entry["annotation"] is not None:
                self._annotate("end", entry["annotation"], service, now, reason)
        for service in started:
            self.applied[service] = {
                "since": wanted[service]["since"],
                "switched_at": now,
                "annotation": None,
            }
            self._seen.add(service)
            self.counts["on", service] += 1
        self._save()
        # After a restart this repeats the backfill with the original switch
        # time; both backfills skip what they have already copied.
        for service in (started if self._synced else wanted):
            self._schedule_backfill(service, self.applied[service]["switched_at"])
        for service in started:
            self.applied[service]["annotation"] = self._annotate("start", service, now)
        if started:
            self._save()
        self._synced = True

    def _schedule_backfill(self, service, switched_at):
        end = switched_at + BACKFILL_MARGIN
        delay = max(0, end + BACKFILL_SETTLE - self.clock())
        self.schedule(delay, lambda: self.backfill(service, end))
        self.schedule(delay, lambda: self._backfill_traces(service, end))

    def _backfill_traces(self, service, end):
        self.trace_backfill(service, end)
        # Scheduled only now, so it cannot overlap a slow first pass.
        self.schedule(TRACE_SECOND_PASS, lambda: self.trace_backfill(service, end))

    def _annotate(self, method, *args):
        if self.annotations is None:
            return None
        try:
            return getattr(self.annotations, method)(*args)
        except Exception:  # an annotation must never block a switch
            self.counts["annotation_failures"] += 1
            log.exception("annotation failed")
            return None

    def _save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.applied))
        os.replace(tmp, self.path)

    def metrics(self) -> str:
        applied, counts = set(self.applied), dict(self.counts)
        lines = ["# TYPE incident_mode_active gauge"]
        lines += [
            f'incident_mode_active{{service="{s}"}} {int(s in applied)}'
            for s in sorted(set(self._seen))
        ]
        lines.append("# TYPE incident_mode_switches_total counter")
        lines += [
            f'incident_mode_switches_total{{service="{k[1]}",direction="{k[0]}"}} {v}'
            for k, v in sorted((k, v) for k, v in counts.items() if isinstance(k, tuple))
        ]
        for name in ("apply_failures", "annotation_failures"):
            lines.append(f"# TYPE incident_mode_{name}_total counter")
            lines.append(f"incident_mode_{name}_total {counts.get(name, 0)}")
        return "\n".join(lines) + "\n" + log_metrics() + trace_metrics()

    def run(self, stop: threading.Event, interval: float = 2) -> None:
        while not stop.is_set():
            self.wake.clear()
            try:
                self.reconcile()
            except Exception:
                log.exception("reconcile failed")
            self.wake.wait(interval)
