"""Test RainMachine switches."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from regenmaschine.errors import UnknownAPICallError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

ZONE = "switch.12345_landscaping"
PROGRAM_ZONE = "switch.12345_flower_box"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switches(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    client: AsyncMock,
) -> None:
    """Test switches."""
    with (
        patch("homeassistant.components.rainmachine.Client", return_value=client),
        patch("homeassistant.components.rainmachine.PLATFORMS", [Platform.SWITCH]),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def _setup_switches(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up RainMachine switches."""
    with patch(
        "homeassistant.components.rainmachine.PLATFORMS",
        [Platform.SWITCH],
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_unsupported_queue(
    hass: HomeAssistant, config_entry: MockConfigEntry, controller: AsyncMock
) -> None:
    """Use the zone state when the controller has no watering queue."""
    controller.watering.queue.side_effect = UnknownAPICallError
    await _setup_switches(hass, config_entry)
    assert hass.states.get(ZONE).state == STATE_OFF


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
async def test_watering_queue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Update zone switches when the watering queue recovers."""
    controller.watering.queue.side_effect = [
        TimeoutError(),
        [
            {"zid": 1, "running": True, "remaining": 30, "pid": 3},
            {"zid": 2, "running": False, "remaining": -1},
            {"zid": 2, "running": False, "machineDuration": 120},
        ],
    ]
    await _setup_switches(hass, config_entry)
    assert hass.states.get(ZONE).state == STATE_OFF

    freezer.tick(timedelta(seconds=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    running = hass.states.get(ZONE)
    assert running.state == STATE_ON
    assert running.attributes["program_id"] == 3
    assert running.attributes["status"] == "Running"
    assert running.attributes["remaining"] == 30
    assert running.attributes["queue_position"] == 1
    queued = hass.states.get(PROGRAM_ZONE)
    assert queued.attributes["status"] == "Queued"
    assert queued.attributes["remaining"] == 120
    assert queued.attributes["queue_position"] == 3


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "zone_state", [pytest.param(1, id="running"), pytest.param(2, id="queued")]
)
@pytest.mark.parametrize(
    ("program_queue", "program_zone_state"),
    [
        pytest.param([], STATE_OFF, id="manual_only"),
        pytest.param(
            [{"zid": 2, "pid": 1, "manual": False, "running": True, "remaining": 30}],
            STATE_ON,
            id="program_running",
        ),
    ],
)
async def test_cancel_queued_zone(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    zone_state: int,
    program_queue: list[dict[str, int | bool]],
    program_zone_state: str,
) -> None:
    """A cancelled manual run overrides a stale zone state."""
    zones = controller.zones.all.return_value
    controller.zones.all.return_value = {**zones, 1: {**zones[1], "state": zone_state}}
    manual = {
        "zid": 1,
        "running": False,
        "manual": True,
        "userDuration": 90,
        "remaining": 0,
    }
    controller.watering.queue.return_value = [
        *program_queue,
        {**manual, "machineDuration": 90},
    ]
    await _setup_switches(hass, config_entry)
    assert hass.states.get(ZONE).state == STATE_ON
    assert hass.states.get(ZONE).attributes["manual"] is True
    assert hass.states.get(PROGRAM_ZONE).state == program_zone_state

    controller.watering.queue.return_value = [
        *program_queue,
        {**manual, "machineDuration": 0},
    ]
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ZONE},
        blocking=True,
    )
    await hass.async_block_till_done()

    controller.zones.stop.assert_awaited_once_with(1)
    zone = hass.states.get(ZONE)
    assert zone.state == STATE_OFF
    assert zone.attributes["status"] == "Not Running"
    assert zone.attributes["queue_position"] is None
    assert zone.attributes["remaining"] is None
    assert zone.attributes["machine_duration"] is None
    assert zone.attributes["manual"] is None
    assert hass.states.get(PROGRAM_ZONE).state == program_zone_state
