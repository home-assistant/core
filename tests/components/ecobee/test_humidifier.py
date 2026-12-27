"""The test for the ecobee thermostat humidifier module."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.ecobee.humidifier import MODE_MANUAL
from homeassistant.components.humidifier import (
    DOMAIN as HUMIDIFIER_DOMAIN,
    MODE_AUTO,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.const import STATE_OFF, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import setup_platform

DEVICE_ID = "humidifier.ecobee"


async def test_attributes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the humidifier attributes are correct."""
    config_entry = await setup_platform(hass, HUMIDIFIER_DOMAIN)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_turn_on(hass: HomeAssistant) -> None:
    """Test the humidifier can be turned on."""
    with patch("pyecobee.Ecobee.set_humidifier_mode") as mock_turn_on:
        await setup_platform(hass, HUMIDIFIER_DOMAIN)

        await hass.services.async_call(
            HUMIDIFIER_DOMAIN,
            HumidifierService.TURN_ON,
            {TargetKey.ENTITY_ID: DEVICE_ID},
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_turn_on.assert_called_once_with(0, "manual")


async def test_turn_off(hass: HomeAssistant) -> None:
    """Test the humidifier can be turned off."""
    with patch("pyecobee.Ecobee.set_humidifier_mode") as mock_turn_off:
        await setup_platform(hass, HUMIDIFIER_DOMAIN)

        await hass.services.async_call(
            HUMIDIFIER_DOMAIN,
            HumidifierService.TURN_OFF,
            {TargetKey.ENTITY_ID: DEVICE_ID},
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_turn_off.assert_called_once_with(0, STATE_OFF)


async def test_set_mode(hass: HomeAssistant) -> None:
    """Test the humidifier can change modes."""
    with patch("pyecobee.Ecobee.set_humidifier_mode") as mock_set_mode:
        await setup_platform(hass, HUMIDIFIER_DOMAIN)

        await hass.services.async_call(
            HUMIDIFIER_DOMAIN,
            HumidifierService.SET_MODE,
            {TargetKey.ENTITY_ID: DEVICE_ID, HumidifierServiceArgument.MODE: MODE_AUTO},
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_set_mode.assert_called_once_with(0, MODE_AUTO)

        await hass.services.async_call(
            HUMIDIFIER_DOMAIN,
            HumidifierService.SET_MODE,
            {
                TargetKey.ENTITY_ID: DEVICE_ID,
                HumidifierServiceArgument.MODE: MODE_MANUAL,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_set_mode.assert_called_with(0, MODE_MANUAL)

        with pytest.raises(ValueError):
            await hass.services.async_call(
                HUMIDIFIER_DOMAIN,
                HumidifierService.SET_MODE,
                {
                    TargetKey.ENTITY_ID: DEVICE_ID,
                    HumidifierServiceArgument.MODE: "ModeThatDoesntExist",
                },
                blocking=True,
            )


async def test_set_humidity(hass: HomeAssistant) -> None:
    """Test the humidifier can set humidity level."""
    with patch("pyecobee.Ecobee.set_humidity") as mock_set_humidity:
        await setup_platform(hass, HUMIDIFIER_DOMAIN)

        await hass.services.async_call(
            HUMIDIFIER_DOMAIN,
            HumidifierService.SET_HUMIDITY,
            {TargetKey.ENTITY_ID: DEVICE_ID, HumidifierServiceArgument.HUMIDITY: 60},
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_set_humidity.assert_called_once_with(0, 60)
