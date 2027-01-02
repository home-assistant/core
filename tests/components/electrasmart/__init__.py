"""Tests for the Electra Air Conditioner integration."""

import asyncio
from collections.abc import Callable
from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.electrasmart.const import SCAN_INTERVAL_SEC
from homeassistant.core import HomeAssistant


async def async_advance_to_next_poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Let the coordinator poll the way it does on its own schedule."""
    freezer.tick(timedelta(seconds=SCAN_INTERVAL_SEC + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def async_settle(attempts: int = 20) -> None:
    """Let the tasks waiting on the loop get their turns."""
    for _ in range(attempts):
        await asyncio.sleep(0)


async def async_wait_until(condition: Callable[[], bool], attempts: int = 20) -> None:
    """Wait for a condition with bounded yields.

    A test that froze the clock cannot wait on a deadline - the loop's clock
    never moves it - so waiting means giving the tasks that make the condition
    true their turns on the loop, and failing loudly if it never holds.
    """
    for _ in range(attempts):
        if condition():
            return
        await asyncio.sleep(0)

    if condition():
        # The last yield was the turn the condition needed.
        return

    raise AssertionError("the condition did not hold")


# The answer the cloud gives a write it takes, as it arrives: the tests build
# their outcomes from it, so the classification under test is the library's.
ACCEPTED_ANSWER = {"status": 0, "data": {"res": 0}}
