"""Test the Litter-Robot binary sensor entity."""

from unittest.mock import MagicMock

import pytest

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant

from .conftest import create_mock_account, setup_integration


@pytest.mark.freeze_time("2022-09-18 23:00:44+00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_binary_sensors(
    hass: HomeAssistant,
    mock_account: MagicMock,
) -> None:
    """Tests binary sensors."""
    await setup_integration(hass, mock_account, BINARY_SENSOR_DOMAIN)

    state = hass.states.get("binary_sensor.test_sleeping")
    assert state.state == "off"
    state = hass.states.get("binary_sensor.test_sleep_mode")
    assert state.state == "on"
    state = hass.states.get("binary_sensor.test_power_status")
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.PLUG
    )
    assert state.state == "on"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_litterhopper_binary_sensors(
    hass: HomeAssistant,
    mock_account_with_litterhopper: MagicMock,
) -> None:
    """Tests LitterHopper-specific binary sensors."""
    await setup_integration(hass, mock_account_with_litterhopper, BINARY_SENSOR_DOMAIN)

    state = hass.states.get("binary_sensor.test_hopper_connected")
    assert state.state == "on"
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.CONNECTIVITY
    )


@pytest.mark.parametrize(
    ("laser_dirty", "expected_state"),
    [(False, "off"), (True, "on")],
)
async def test_litter_robot_4_laser_dirty(
    hass: HomeAssistant,
    laser_dirty: bool,
    expected_state: str,
) -> None:
    """Tests the Litter-Robot 4 laser dirty binary sensor."""
    account = create_mock_account(robot_data={"isLaserDirty": laser_dirty}, v4=True)
    await setup_integration(hass, account, BINARY_SENSOR_DOMAIN)

    state = hass.states.get("binary_sensor.test_laser_dirty")
    assert state
    assert state.state == expected_state
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.PROBLEM
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_litter_robot_5_binary_sensors(
    hass: HomeAssistant,
    mock_account_with_litterrobot_5: MagicMock,
) -> None:
    """Tests Litter-Robot 5 binary sensors."""
    await setup_integration(hass, mock_account_with_litterrobot_5, BINARY_SENSOR_DOMAIN)

    state = hass.states.get("binary_sensor.test_drawer_removed")
    assert state
    assert state.state == "off"
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.PROBLEM
    )

    state = hass.states.get("binary_sensor.test_bonnet_removed")
    assert state
    assert state.state == "off"
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.PROBLEM
    )

    state = hass.states.get("binary_sensor.test_laser_dirty")
    assert state
    assert state.state == "off"
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.PROBLEM
    )

    state = hass.states.get("binary_sensor.test_hopper_connected")
    assert state
    assert state.state == "on"
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.CONNECTIVITY
    )


@pytest.mark.parametrize(
    "account_fixture",
    [
        pytest.param("mock_account", id="litter_robot_3"),
        pytest.param("mock_account_with_litterrobot_4", id="litter_robot_4"),
        pytest.param("mock_account_with_litterrobot_5", id="litter_robot_5"),
        pytest.param("mock_account_with_feederrobot", id="feeder_robot"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_online_sensor(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    account_fixture: str,
) -> None:
    """Tests the online binary sensor for each robot type."""
    account: MagicMock = request.getfixturevalue(account_fixture)
    await setup_integration(hass, account, BINARY_SENSOR_DOMAIN)

    state = hass.states.get("binary_sensor.test_online")
    assert state
    assert state.state == "on"
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.CONNECTIVITY
    )
