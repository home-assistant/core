"""The tests for the binary sensor platform of evohome."""

from collections.abc import Generator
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
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import location_status_fixture

pytestmark = pytest.mark.usefixtures("binary_sensor_only", "evohome")


async def _poll_with_faults(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    faults: dict[str, str],
) -> dict[str, str]:
    """Poll the location with these faults, and return the sensors' states."""

    status: dict[str, Any] = deepcopy(location_status_fixture(install))
    gwy = status["gateways"][0]
    tcs = gwy["temperatureControlSystems"][0]
    devices = {
        "gateway": gwy,
        "controller": tcs,
        "zone": tcs["zones"][1],
        "dhw": tcs["dhw"],
    }
    for device in devices.values():
        device["activeFaults"] = []
    for name, fault_type in faults.items():
        devices[name]["activeFaults"] = [
            {"faultType": fault_type, "since": "2024-07-10T11:00:00"}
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
    ("device", "fault_type", "expected"),
    [
        pytest.param(
            "zone",
            "TempZoneActuatorLowBattery",
            {"3432576_actuator_battery": STATE_ON},
            id="zone_actuator",
        ),
        pytest.param(
            "zone",
            "TempZoneSensorLowBattery",
            {"3432576_sensor_battery": STATE_ON},
            id="zone_sensor",
        ),
        pytest.param(
            "zone",
            "TempZoneActuatorCommunicationLost",
            {"3432576_actuator_connection": STATE_OFF},
            id="zone_actuator_connection",
        ),
        pytest.param(
            "zone",
            "TempZoneSensorCommunicationLost",
            {"3432576_sensor_connection": STATE_OFF},
            id="zone_sensor_connection",
        ),
        pytest.param(
            "dhw",
            "DHWActuatorCommunicationLost",
            {"3933910_actuator_connection": STATE_OFF},
            id="dhw_actuator_connection",
        ),
        pytest.param(
            "dhw",
            "DHWSensorCommunicationLost",
            {"3933910_sensor_connection": STATE_OFF},
            id="dhw_sensor_connection",
        ),
        pytest.param(
            "controller",
            "DHWSensorCommunicationLost",
            {"3933910_sensor_connection": STATE_OFF},
            id="dhw_sensor_connection_on_controller",
        ),
        pytest.param(
            "gateway",
            "DHWSensorCommunicationLost",
            {"3933910_sensor_connection": STATE_OFF},
            id="dhw_sensor_connection_on_gateway",
        ),
        pytest.param(
            "controller",
            "BoilerCommunicationLost",
            {"3432522_boiler_connection": STATE_OFF},
            id="boiler_connection",
        ),
        pytest.param(
            "controller",
            "ChValveCommunicationLost",
            {"3432522_ch_valve_connection": STATE_OFF},
            id="ch_valve_connection",
        ),
        pytest.param(
            "dhw",
            "DHWSensorFailure",
            {"3933910_problem": STATE_ON},
            id="dhw_problem",
        ),
        pytest.param(
            "zone",
            "SomeNewFault",
            {"3432576_problem": STATE_ON},
            id="zone_problem_unknown_type",
        ),
        pytest.param(
            "controller",
            "BoilerServiceRequired",
            {"3432522_controller_problem": STATE_ON},
            id="controller_problem",
        ),
        pytest.param(
            "gateway",
            "SomeNewFault",
            {"3432522_gateway_problem": STATE_ON},
            id="gateway_problem_unknown_type",
        ),
        pytest.param(
            "dhw",
            "DHWSensorLowBattery",
            {"3933910_sensor_battery": STATE_ON},
            id="dhw_sensor",
        ),
    ],
)
async def test_binary_sensors_follow_faults(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    device: str,
    fault_type: str,
    expected: dict[str, str],
) -> None:
    """Test only the sensor of a fault changes, and only while there is the fault."""

    poll = partial(_poll_with_faults, hass, entity_registry, freezer, install)

    normal = await poll({})
    faulty = await poll({device: fault_type})
    assert {k: v for k, v in faulty.items() if v != normal[k]} == expected
    assert await poll({}) == normal


@pytest.mark.parametrize("install", ["default"])
@pytest.mark.parametrize(
    ("faults", "expected"),
    [
        pytest.param(
            {"gateway": "GatewayCommunicationLost"},
            {
                "3432522_gateway_connection": STATE_OFF,
                "3432522_gateway_problem": STATE_OFF,
            },
            id="gateway",
        ),
        pytest.param(
            {"controller": "TempControlSystemCommunicationLost"},
            {
                "3432522_gateway_connection": STATE_ON,
                "3432522_controller_connection": STATE_OFF,
                "3432522_gateway_problem": STATE_OFF,
                "3432522_controller_problem": STATE_OFF,
            },
            id="controller",
        ),
        pytest.param(
            {
                "gateway": "GatewayCommunicationLost",
                "controller": "TempControlSystemCommunicationLost",
            },
            {
                "3432522_gateway_connection": STATE_OFF,
                "3432522_gateway_problem": STATE_OFF,
            },
            id="gateway_and_controller",
        ),
        pytest.param(
            {
                "controller": "TempControlSystemCommunicationLost",
                "zone": "TempZoneActuatorCommunicationLost",
            },
            {
                "3432522_gateway_connection": STATE_ON,
                "3432522_controller_connection": STATE_OFF,
                "3432522_gateway_problem": STATE_OFF,
                "3432522_controller_problem": STATE_OFF,
            },
            id="controller_and_zone_connection",
        ),
        pytest.param(
            {
                "gateway": "GatewayCommunicationLost",
                "dhw": "DHWSensorFailure",
            },
            {
                "3432522_gateway_connection": STATE_OFF,
                "3432522_gateway_problem": STATE_OFF,
            },
            id="gateway_and_dhw_problem",
        ),
        pytest.param(
            {
                "gateway": "GatewayCommunicationLost",
                "zone": "TempZoneActuatorLowBattery",
            },
            {
                "3432522_gateway_connection": STATE_OFF,
                "3432522_gateway_problem": STATE_OFF,
                "3432576_actuator_battery": STATE_ON,
            },
            id="gateway_and_zone_battery",
        ),
    ],
)
async def test_children_of_lost_parent(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    install: str,
    faults: dict[str, str],
    expected: dict[str, str],
) -> None:
    """Test sensors below a lost gateway/controller are unknown, except batteries."""

    poll = partial(_poll_with_faults, hass, entity_registry, freezer, install)

    normal = await poll({})
    assert STATE_UNKNOWN not in normal.values()
    not_batteries = [k for k in normal if not k.endswith("_battery")]
    assert await poll(faults) == (
        normal | dict.fromkeys(not_batteries, STATE_UNKNOWN) | expected
    )
    assert await poll({}) == normal
