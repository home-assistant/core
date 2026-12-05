"""Recover lock transitions that occurred between state updates."""

from collections.abc import Sequence
from datetime import datetime

from pyschlage.log import LOG_ACTION_CLEARED, LOG_ACTION_READ, LockLog

_ACTIVITY_TYPES: dict[int, tuple[str, str]] = {
    1: ("locked", "keypad"),
    2: ("unlocked", "keypad"),
    3: ("locked", "thumbturn"),
    4: ("unlocked", "thumbturn"),
    5: ("locked", "one_touch"),
    6: ("locked", "mobile_device"),
    7: ("unlocked", "mobile_device"),
    8: ("locked", "time"),
    9: ("unlocked", "time"),
    25: ("locked", "remote"),
    26: ("unlocked", "remote"),
    47: ("locked", "scheduled_locking"),
    52: ("unlocked", "apple_key"),
    53: ("locked", "apple_key"),
    59: ("locked", "uwb"),
    60: ("unlocked", "uwb"),
    68: ("unlocked", "inside_push_button"),
    69: ("locked", "inside_push_button"),
    70: ("unlocked", "inside_lever"),
    74: ("locked", "key_fob"),
    75: ("unlocked", "key_fob"),
    76: ("unlocked", "mechanical_key"),
    81: ("locked", "linked_lock"),
    82: ("unlocked", "linked_lock"),
}


def missed_transitions(
    logs: Sequence[LockLog],
    since: datetime,
    until: datetime,
    previous: str,
    current: str,
) -> list[tuple[datetime, str, str]]:
    """Find history transitions that can be reconciled with both lock snapshots."""
    state = previous
    transitions: list[tuple[datetime, str, str]] = []
    for log in sorted(logs, key=lambda item: item.created_at):
        if (
            not since < log.created_at <= until
            or log.action in (LOG_ACTION_READ, LOG_ACTION_CLEARED)
            or (activity := _ACTIVITY_TYPES.get(log.event_code)) is None
            or activity[0] == state
        ):
            continue
        state, source = activity
        transitions.append((log.created_at, state, source))

    if state != current:
        return []
    # The existing state change already reports the final transition.
    if previous != current and transitions:
        transitions.pop()
    return transitions
