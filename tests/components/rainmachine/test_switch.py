"""Test RainMachine switches."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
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


@pytest.mark.usefixtures("patch_rainmachine", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("program_queue", "program_zone_state", "completion"),
    [
        pytest.param([], STATE_OFF, STATE_UNKNOWN, id="manual_only"),
        pytest.param(
            [{"zid": 2, "pid": 1, "manual": False, "running": True, "remaining": 30}],
            STATE_ON,
            "2026-01-01T00:00:30+00:00",
            id="program_running",
        ),
    ],
)
async def test_cancel_queued_zone(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    controller: AsyncMock,
    freezer: FrozenDateTimeFactory,
    program_queue: list[dict[str, int | bool]],
    program_zone_state: str,
    completion: str,
) -> None:
    """A cancelled manual run overrides a stale queued zone state."""
    freezer.move_to("2026-01-01T00:00:00+00:00")
    zones = controller.zones.all.return_value
    controller.zones.all.return_value = {**zones, 1: {**zones[1], "state": 2}}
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
    with patch(
        "homeassistant.components.rainmachine.PLATFORMS",
        [Platform.SENSOR, Platform.SWITCH],
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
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
    assert (
        hass.states.get("sensor.12345_watering_queue_completion_time").state
        == completion
    )
