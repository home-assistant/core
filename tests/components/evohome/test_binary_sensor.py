"""The tests for the binary sensor platform of evohome."""

from collections.abc import Callable, Iterator
from copy import deepcopy
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.evohome.const import DOMAIN, SCAN_INTERVAL_DEFAULT
from homeassistant.const import STATE_ON, Platform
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
    ("get_status", "fault_type", "expected"),
    [
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "TempZoneActuatorLowBattery",
            {"3432576_actuator_battery"},
            id="zone_actuator",
        ),
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "TempZoneSensorLowBattery",
            {"3432576_sensor_battery"},
            id="zone_sensor",
        ),
        pytest.param(
            lambda tcs: tcs["zones"][1],
            "TempZoneActuatorCommunicationLost",
            set(),
            id="zone_other_fault",
        ),
        pytest.param(
            lambda tcs: tcs["dhw"],
            "DHWSensorLowBattery",
            {"3933910_sensor_battery"},
            id="dhw_sensor",
        ),
    ],
)
@pytest.mark.usefixtures("evohome")
async def test_battery_sensors_follow_faults(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    get_status: Callable[[dict[str, Any]], dict[str, Any]],
    fault_type: str,
    expected: set[str],
) -> None:
    """Test only the sensor of a low battery is on, and only while it has the fault."""

    async def poll(faults: list[dict[str, str]]) -> set[str]:
        """Poll the location with these faults, and return the sensors that are on."""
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

        return {
            entity_registry.entities[entity_id].unique_id
            for entity_id in hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)
            if hass.states.is_state(entity_id, STATE_ON)
        }

    assert await poll([]) == set()
    assert (
        await poll([{"faultType": fault_type, "since": "2024-07-10T11:00:00"}])
        == expected
    )
    assert await poll([]) == set()
