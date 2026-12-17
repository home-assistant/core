"""Tests for Imou light platform."""

from unittest.mock import MagicMock

from pyimouapi.bulb_light import apply_bulb_properties, properties_for_turn_off
from pyimouapi.exceptions import ImouException, InvalidAppIdOrSecretException
from pyimouapi.ha_device import ImouHaDevice
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.imou.light import PARAM_BULB
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightService,
    LightServiceArgument,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import light_mock_devices


async def _apply_bulb_light(device: ImouHaDevice, properties: dict[str, int]) -> None:
    """Simulate the vendor API updating bulb state after a command."""
    apply_bulb_properties(device.bulb_light, properties)


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [light_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_light_entities_snapshot(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Snapshot light entities created from the mock device list."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_setup_skips_devices_without_a_bulb(
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A camera or plug without bulb state does not get a light entity."""
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entry for entry in entries if entry.domain == LIGHT_DOMAIN] == []


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [light_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_turn_off_via_service(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Turning the bulb off writes the relay off."""
    mock_imou_ha_device_manager.async_set_bulb_light.side_effect = _apply_bulb_light
    entity_id = entity_registry.async_get_entity_id(
        LIGHT_DOMAIN, "imou", f"d1${PARAM_BULB}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_imou_ha_device_manager.async_set_bulb_light.assert_awaited_once()
    assert (
        mock_imou_ha_device_manager.async_set_bulb_light.await_args.args[1]
        == properties_for_turn_off()
    )
    assert hass.states.get(entity_id).state == "off"


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [light_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_turn_on_color_and_effect(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Color and scene writes go through one bulb property call."""
    mock_imou_ha_device_manager.async_set_bulb_light.side_effect = _apply_bulb_light
    entity_id = entity_registry.async_get_entity_id(
        LIGHT_DOMAIN, "imou", f"d1${PARAM_BULB}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: entity_id,
            LightServiceArgument.HS_COLOR: [120, 80],
            LightServiceArgument.BRIGHTNESS: 128,
        },
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.state == "on"
    assert state.attributes["color_mode"] == ColorMode.HS

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id, LightServiceArgument.EFFECT: "Movie"},
        blocking=True,
    )
    state = hass.states.get(entity_id)
    assert state.attributes["effect"] == "Movie"
    assert state.attributes["color_mode"] == ColorMode.ONOFF


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [light_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_unknown_effect(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """An unknown scene name is a translated error and does not call the cloud."""
    entity_id = entity_registry.async_get_entity_id(
        LIGHT_DOMAIN, "imou", f"d1${PARAM_BULB}"
    )
    assert entity_id is not None

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: entity_id,
                LightServiceArgument.EFFECT: "Not a scene",
            },
            blocking=True,
        )

    assert err.value.translation_key == "unknown_bulb_effect"
    mock_imou_ha_device_manager.async_set_bulb_light.assert_not_called()


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [light_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_turn_on_service_propagates_api_error(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """A refused light change raises a translated HomeAssistantError."""
    mock_imou_ha_device_manager.async_set_bulb_light.side_effect = ImouException(
        "rejected"
    )
    entity_id = entity_registry.async_get_entity_id(
        LIGHT_DOMAIN, "imou", f"d1${PARAM_BULB}"
    )
    assert entity_id is not None

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert err.value.translation_key == "set_bulb_light_failed"


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]], indirect=True)
@pytest.mark.parametrize("imou_mock_devices", [light_mock_devices], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_turn_on_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_imou_ha_device_manager: MagicMock,
) -> None:
    """Rejected credentials while changing the bulb start reauthentication."""
    mock_imou_ha_device_manager.async_set_bulb_light.side_effect = (
        InvalidAppIdOrSecretException("bad")
    )
    entity_id = hass.states.async_all("light")[0].entity_id

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
