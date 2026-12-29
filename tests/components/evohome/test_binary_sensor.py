"""The tests for the binary sensor platform of evohome."""

from collections.abc import Callable, Generator
from copy import deepcopy
from functools import partial
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.evohome.const import DOMAIN, SCAN_INTERVAL_DEFAULT
from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import location_status_fixture

pytestmark = pytest.mark.usefixtures("binary_sensor_only", "evohome")


async def _poll_with_faults(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    get_status: Callable[[dict[str, Any]], dict[str, Any]],
    *fault_types: str,
) -> dict[str, str]:
    """Poll the location with these faults, and return the sensors' states."""

    status: dict[str, Any] = deepcopy(location_status_fixture(install))
    get_status(status["gateways"][0])["activeFaults"] = [
        {"faultType": f, "since": "2024-07-10T11:00:00"} for f in fault_types
    ]

    with patch(
        "tests.components.evohome.conftest.location_status_fixture",
        return_value=status,
    ):
        freezer.tick(SCAN_INTERVAL_DEFAULT)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    return {
        entity_registry.entities[state.entity_id].unique_id: state.state
        for state in hass.states.async_all(BINARY_SENSOR_DOMAIN)
    }


@pytest.fixture
def binary_sensor_only() -> Generator[None]:
    """Set up only the binary sensor platform."""
    with patch("homeassistant.components.evohome.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


@pytest.mark.parametrize("install", ["sys_006"])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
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
            lambda gwy: gwy["temperatureControlSystems"][0]["zones"][1],
            "TempZoneActuatorLowBattery",
            {"3432576_actuator_battery": STATE_ON},
            id="zone_actuator",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["zones"][1],
            "TempZoneSensorLowBattery",
            {"3432576_sensor_battery": STATE_ON},
            id="zone_sensor",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["zones"][1],
            "TempZoneActuatorCommunicationLost",
            {"3432576_actuator_connection": STATE_OFF},
            id="zone_actuator_connection",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["zones"][1],
            "TempZoneSensorCommunicationLost",
            {"3432576_sensor_connection": STATE_OFF},
            id="zone_sensor_connection",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["dhw"],
            "DHWActuatorCommunicationLost",
            {"3933910_actuator_connection": STATE_OFF},
            id="dhw_actuator_connection",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["dhw"],
            "DHWSensorCommunicationLost",
            {"3933910_sensor_connection": STATE_OFF},
            id="dhw_sensor_connection",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0],
            "BoilerCommunicationLost",
            {"3432522_boiler_connection": STATE_OFF},
            id="boiler_connection",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0],
            "ChValveCommunicationLost",
            {"3432522_ch_valve_connection": STATE_OFF},
            id="ch_valve_connection",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["dhw"],
            "DHWSensorFailure",
            {},
            id="other_fault",
        ),
        pytest.param(
            lambda gwy: gwy["temperatureControlSystems"][0]["dhw"],
            "DHWSensorLowBattery",
            {"3933910_sensor_battery": STATE_ON},
            id="dhw_sensor",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_binary_sensors_follow_faults(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    get_status: Callable[[dict[str, Any]], dict[str, Any]],
    fault_type: str,
    expected: dict[str, str],
) -> None:
    """Test only the sensor of a fault changes, and only while there is the fault."""

    poll = partial(
        _poll_with_faults, hass, entity_registry, freezer, install, get_status
    )

    normal = await poll()
    faulty = await poll(fault_type)
    assert {k: v for k, v in faulty.items() if v != normal[k]} == expected
    assert await poll() == normal


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_gateway_offline(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
) -> None:
    """Test every connection is lost if the gateway's is, but no battery changes."""

    poll = partial(
        _poll_with_faults, hass, entity_registry, freezer, install, lambda gwy: gwy
    )

    normal = await poll()
    offline = await poll("GatewayCommunicationLost")

    changed = {k: v for k, v in offline.items() if v != normal[k]}
    assert changed == {k: STATE_OFF for k in normal if k.endswith("_connection")}
    assert await poll() == normal
