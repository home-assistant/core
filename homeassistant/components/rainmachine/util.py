"""Define RainMachine utilities."""

from enum import StrEnum
from typing import Any

from regenmaschine import Client
from regenmaschine.controller import Controller

from homeassistant.core import callback


class RunStates(StrEnum):
    """Define an enum for program/zone run states."""

    NOT_RUNNING = "Not Running"
    QUEUED = "Queued"
    RUNNING = "Running"


RUN_STATE_MAP = {
    0: RunStates.NOT_RUNNING,
    1: RunStates.RUNNING,
    2: RunStates.QUEUED,
}


def queue_entry_timing(entry: dict[str, Any]) -> tuple[int | None, bool]:
    """Return remaining seconds and whether the controller stopped this run."""
    running = entry.get("running")
    remaining = entry.get("remaining")
    duration = entry.get("machineDuration")
    if not running and duration == remaining == 0:
        # Stopped entries may linger with a positive userDuration.
        return None, True

    seconds = remaining if running or remaining else duration
    if seconds is None or seconds < 0:
        return None, False
    return seconds, False


def key_exists(data: dict[str, Any], search_key: str) -> bool:
    """Return whether a key exists in a nested dict."""
    for key, value in data.items():
        if key == search_key:
            return True
        if isinstance(value, dict):
            return key_exists(value, search_key)
    return False


@callback
def get_client_controller(client: Client) -> Controller:
    """Return the first local controller."""
    return next(iter(client.controllers.values()))
