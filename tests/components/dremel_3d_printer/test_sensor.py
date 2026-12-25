"""Sensor tests for the Dremel 3D Printer integration."""

from datetime import datetime, timedelta
from unittest.mock import patch

from dremel3dpy import Dremel3DPrinter
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import UTC


@pytest.mark.usefixtures("connection", "entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test we get sensor data."""
    freezer.move_to(datetime(2023, 5, 31, 13, 30, tzinfo=UTC))
    with patch(
        "homeassistant.components.dremel_3d_printer.PLATFORMS",
        [Platform.SENSOR],
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("remaining_delta", "expected_completion"),
    [
        pytest.param(90, "2023-05-31T14:32:16+00:00", id="jitter_held"),
        pytest.param(300, "2023-05-31T14:37:16+00:00", id="change_shown"),
    ],
)
@pytest.mark.usefixtures("connection", "entity_registry_enabled_by_default")
async def test_completion_time_ignores_variance(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    remaining_delta: int,
    expected_completion: str,
) -> None:
    """Test the completion time ignores small changes from polling jitter."""
    entity_id = "sensor.dremel_3d45_completion_time"
    freezer.move_to(datetime(2023, 5, 31, 13, 30, tzinfo=UTC))
    with patch(
        "homeassistant.components.dremel_3d_printer.PLATFORMS",
        [Platform.SENSOR],
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2023-05-31T14:32:16+00:00"

    def _refresh(api: Dremel3DPrinter) -> None:
        api.get_job_status()["remaining_time"] = 3736 - 10 + remaining_delta

    with patch.object(Dremel3DPrinter, "refresh", autospec=True, side_effect=_refresh):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_completion
