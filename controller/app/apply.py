"""The step that makes Alloy match the wanted modes. Issue #6 replaces the body.

Contract: `services` is the complete set that must be in Incident Mode; every
other service is in normal mode. Return only once the change is live. Raise on
failure: the controller calls again until it succeeds. It is also called on
startup, so it must be safe to repeat.
"""

import logging


def apply_modes(services: frozenset[str]) -> None:
    logging.getLogger(__name__).warning(
        "apply step not implemented (issue #6); wanted incident services: %s",
        sorted(services),
    )
