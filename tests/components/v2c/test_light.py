"""Test the V2C light platform."""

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
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import init_integration


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_light(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the light entities."""
    mock_v2c_client.get_data.return_value.light_led = 100
    mock_v2c_client.get_data.return_value.logo_led = 1

    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_light_led_reported_brightness(
    hass: HomeAssistant,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the reported Light LED percentage is converted to brightness."""
    mock_v2c_client.get_data.return_value.light_led = 50
    mock_v2c_client.get_data.return_value.logo_led = 1

    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    state = hass.states.get("light.evse_1_1_1_1_light_led")
    assert state is not None
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_light_turn_on_off(
    hass: HomeAssistant,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning light entities on and off."""
    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: "light.evse_1_1_1_1_logo_led"},
        blocking=True,
    )

    mock_v2c_client.logo_led.assert_called_once_with(1)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: "light.evse_1_1_1_1_light_led"},
        blocking=True,
    )

    mock_v2c_client.light_led.assert_called_once_with(0)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_light_led_set_brightness(
    hass: HomeAssistant,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting Light LED brightness."""
    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.evse_1_1_1_1_light_led",
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )

    mock_v2c_client.light_led.assert_called_once_with(50)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_light_led_set_low_brightness(
    hass: HomeAssistant,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting Light LED low brightness."""
    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: "light.evse_1_1_1_1_light_led",
            LightServiceArgument.BRIGHTNESS: 1,
        },
        blocking=True,
    )

    mock_v2c_client.light_led.assert_called_once_with(1)


async def test_light_led_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test Light LED entity is disabled by default."""

    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    entity_id = "light.evse_1_1_1_1_light_led"
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None


@pytest.mark.parametrize(
    ("field", "entity_id"),
    [
        ("light_led", "light.evse_1_1_1_1_light_led"),
        ("logo_led", "light.evse_1_1_1_1_logo_led"),
    ],
)
async def test_led_not_created_when_missing(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    field: str,
    entity_id: str,
) -> None:
    """Test missing LED entities are not created."""
    setattr(mock_v2c_client.get_data.return_value, field, None)

    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    assert entity_registry.async_get(entity_id) is None
    assert hass.states.get(entity_id) is None


async def test_logo_led_enabled_when_present(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_v2c_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test Logo LED entity is enabled when supported."""
    with patch("homeassistant.components.v2c.PLATFORMS", [Platform.LIGHT]):
        await init_integration(hass, mock_config_entry)

    entity_id = "light.evse_1_1_1_1_logo_led"
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by is None
    assert hass.states.get(entity_id) is not None
