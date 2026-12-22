"""Tests for the Niko Home Control Light platform."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import find_update_callback, setup_integration


async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_niko_home_control_connection: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch(
        "homeassistant.components.niko_home_control.PLATFORMS", [Platform.LIGHT]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("light_id", "data", "set_brightness"),
    [
        (0, {TargetKey.ENTITY_ID: "light.room_light"}, None),
        (
            1,
            {
                TargetKey.ENTITY_ID: "light.room_dimmable_light",
                LightServiceArgument.BRIGHTNESS: 50,
            },
            50,
        ),
    ],
)
async def test_turning_on(
    hass: HomeAssistant,
    mock_niko_home_control_connection: AsyncMock,
    mock_config_entry: MockConfigEntry,
    light_id: int,
    data: dict[str, Any],
    set_brightness: int,
) -> None:
    """Test turning on the light."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        data,
        blocking=True,
    )
    mock_niko_home_control_connection.lights[light_id].turn_on.assert_called_once_with(
        set_brightness
    )


@pytest.mark.parametrize(
    ("light_id", "entity_id"),
    [
        (0, "light.room_light"),
        (1, "light.room_dimmable_light"),
    ],
)
async def test_turning_off(
    hass: HomeAssistant,
    mock_niko_home_control_connection: AsyncMock,
    mock_config_entry: MockConfigEntry,
    light_id: int,
    entity_id: str,
) -> None:
    """Test turning on the light."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_niko_home_control_connection.lights[
        light_id
    ].turn_off.assert_called_once_with()


async def test_updating(
    hass: HomeAssistant,
    mock_niko_home_control_connection: AsyncMock,
    mock_config_entry: MockConfigEntry,
    light: AsyncMock,
    dimmable_light: AsyncMock,
) -> None:
    """Test turning on the light."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("light.room_light").state == STATE_ON

    light.state = 0
    await find_update_callback(mock_niko_home_control_connection, 1)(0)
    await hass.async_block_till_done()

    assert hass.states.get("light.room_light").state == STATE_OFF

    assert hass.states.get("light.room_dimmable_light").state == STATE_ON
    assert (
        hass.states.get("light.room_dimmable_light").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        == 100
    )

    dimmable_light.state = 204
    await find_update_callback(mock_niko_home_control_connection, 2)(204)
    await hass.async_block_till_done()

    assert hass.states.get("light.room_dimmable_light").state == STATE_ON
    assert (
        hass.states.get("light.room_dimmable_light").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        == 204
    )

    dimmable_light.state = 0
    await find_update_callback(mock_niko_home_control_connection, 2)(0)
    await hass.async_block_till_done()

    assert hass.states.get("light.room_dimmable_light").state == STATE_OFF
    assert (
        hass.states.get("light.room_dimmable_light").attributes[
            LightEntityStateAttribute.BRIGHTNESS
        ]
        is None
    )
