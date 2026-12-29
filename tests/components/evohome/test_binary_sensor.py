"""The tests for the binary sensor platform of evohome."""

from collections.abc import Callable, Iterator
from copy import deepcopy
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.evohome.const import DOMAIN, SCAN_INTERVAL_DEFAULT
from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import location_status_fixture
from .const import TEST_INSTALLS


@pytest.fixture
def binary_sensor_only() -> Iterator[None]:
    """Set up only the binary sensor platform."""
    with patch("homeassistant.components.evohome.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


@pytest.mark.parametrize("install", [*TEST_INSTALLS, "botched"])
@pytest.mark.usefixtures("binary_sensor_only", "evohome")
async def test_setup_platform(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the binary sensors created after setup of evohome."""

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("get_status", "unique_id", "fault_type", "expected"),
    [
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "3432576_battery",
            "TempZoneActuatorLowBattery",
            STATE_ON,
            id="zone_actuator",
        ),
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "3432576_battery",
            "TempZoneSensorLowBattery",
            STATE_ON,
            id="zone_sensor",
        ),
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "3432576_battery",
            "TempZoneSomethingElseLowBattery",
            STATE_ON,
            id="zone_unknown_low_battery",
        ),
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "3432576_battery",
            "TempZoneActuatorCommunicationLost",
            STATE_OFF,
            id="zone_other_fault",
        ),
        pytest.param(
            lambda tcs: tcs["dhw"],
            "3933910_battery",
            "DHWSensorLowBattery",
            STATE_ON,
            id="dhw_sensor",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_battery_sensor_follows_faults(
    hass: HomeAssistant,
    entity_id: Callable[[Platform, str], str],
    freezer: FrozenDateTimeFactory,
    install: str,
    get_status: Callable[[dict[str, Any]], dict[str, Any]],
    unique_id: str,
    fault_type: str,
    expected: str,
) -> None:
    """Test a battery sensor is on only while there is a low battery fault."""

    battery_id = entity_id(Platform.BINARY_SENSOR, unique_id)

    async def poll(faults: list[dict[str, str]]) -> str:
        """Poll the location, with these faults, and return the sensor's state."""
        status: dict[str, Any] = deepcopy(location_status_fixture(install))
        tcs_status = status["gateways"][0]["temperatureControlSystems"][0]
        get_status(tcs_status)["activeFaults"] = faults

        with patch(
            "tests.components.evohome.conftest.location_status_fixture",
            return_value=status,
        ):
            freezer.tick(SCAN_INTERVAL_DEFAULT)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

        state = hass.states.get(battery_id)
        assert state is not None
        return state.state

    assert await poll([]) == STATE_OFF
    assert (
        await poll([{"faultType": fault_type, "since": "2024-07-10T11:00:00"}])
        == expected
    )
    assert await poll([]) == STATE_OFF
