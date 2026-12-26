"""Tests for the Abode module."""

from http import HTTPStatus
from unittest.mock import patch

from jaraco.abode.exceptions import (
    AuthenticationException as AbodeAuthenticationException,
    Exception as AbodeException,
)
import pytest
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.abode.const import DOMAIN
from homeassistant.components.abode.services import AbodeService, AbodeServiceArgument
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .common import setup_platform

REJECTED = "Failed to remove device entry, rejected by integration"


async def test_change_settings(hass: HomeAssistant) -> None:
    """Test change_setting service."""
    await setup_platform(hass, ALARM_DOMAIN)

    with patch("jaraco.abode.client.Client.set_setting") as mock_set_setting:
        await hass.services.async_call(
            DOMAIN,
            AbodeService.CHANGE_SETTING,
            {
                AbodeServiceArgument.SETTING: "confirm_snd",
                AbodeServiceArgument.VALUE: "loud",
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        mock_set_setting.assert_called_once()


async def test_change_settings_error(hass: HomeAssistant) -> None:
    """Test change_setting service reports errors."""
    await setup_platform(hass, ALARM_DOMAIN)

    with (
        patch(
            "jaraco.abode.client.Client.set_setting",
            side_effect=AbodeException((2, "Request failed")),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            AbodeService.CHANGE_SETTING,
            {
                AbodeServiceArgument.SETTING: "confirm_snd",
                AbodeServiceArgument.VALUE: "loud",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "change_setting_failed"
    assert exc_info.value.translation_placeholders == {"error": "(2, 'Request failed')"}


async def test_add_unique_id(hass: HomeAssistant) -> None:
    """Test unique_id is set to Abode username."""
    mock_entry = await setup_platform(hass, ALARM_DOMAIN)
    # Set unique_id to None to match previous config entries
    hass.config_entries.async_update_entry(entry=mock_entry, unique_id=None)
    await hass.async_block_till_done()

    assert mock_entry.unique_id is None

    # The reload creates a new client, which would otherwise open a real socket
    with patch("jaraco.abode.event_controller.sio"):
        await hass.config_entries.async_reload(mock_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_entry.unique_id == mock_entry.data[CONF_USERNAME]


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test unloading the Abode entry."""
    mock_entry = await setup_platform(hass, ALARM_DOMAIN)

    with (
        patch("jaraco.abode.client.Client.logout") as mock_logout,
        patch("jaraco.abode.event_controller.EventController.stop") as mock_events_stop,
    ):
        assert await hass.config_entries.async_unload(mock_entry.entry_id)
    mock_logout.assert_called_once()
    mock_events_stop.assert_called_once()


async def test_invalid_credentials(hass: HomeAssistant) -> None:
    """Test Abode credentials changing."""
    with patch(
        "homeassistant.components.abode.Abode",
        side_effect=AbodeAuthenticationException(
            (HTTPStatus.BAD_REQUEST, "auth error")
        ),
    ):
        config_entry = await setup_platform(hass, ALARM_DOMAIN)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"

    hass.config_entries.flow.async_abort(flows[0]["flow_id"])
    assert not hass.config_entries.flow.async_progress()


async def test_raise_config_entry_not_ready_when_offline(hass: HomeAssistant) -> None:
    """Config entry state is SETUP_RETRY when abode is offline."""
    with patch(
        "homeassistant.components.abode.Abode",
        side_effect=AbodeException("any"),
    ):
        config_entry = await setup_platform(hass, ALARM_DOMAIN)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    assert hass.config_entries.flow.async_progress() == []


async def test_remove_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test only devices no longer in the Abode account can be removed."""
    assert await async_setup_component(hass, "config", {})
    mock_entry = await setup_platform(hass, BINARY_SENSOR_DOMAIN)
    client = await hass_ws_client(hass)

    live_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "RF:01430030"), mock_entry.entry_id
    )
    assert live_device is not None
    response = await client.remove_device(live_device.id)
    assert not response["success"]
    assert response["error"]["message"] == REJECTED
    assert device_registry.async_get(live_device.id) is not None

    # The alarm panel is still in the account, though not a peripheral device
    panel_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(DOMAIN, "area_1")},
    )
    response = await client.remove_device(panel_device.id)
    assert not response["success"]
    assert response["error"]["message"] == REJECTED
    assert device_registry.async_get(panel_device.id) is not None

    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(DOMAIN, "RF:deadbeef")},
    )
    response = await client.remove_device(stale_device.id)
    assert response["success"]
    assert device_registry.async_get(stale_device.id) is None


async def test_remove_device_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test devices can't be removed while the entry is not loaded."""
    assert await async_setup_component(hass, "config", {})
    mock_entry = await setup_platform(hass, BINARY_SENSOR_DOMAIN)
    client = await hass_ws_client(hass)

    stale_device = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(DOMAIN, "RF:deadbeef")},
    )
    assert await hass.config_entries.async_unload(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.NOT_LOADED

    response = await client.remove_device(stale_device.id)
    assert not response["success"]
    assert response["error"]["message"] == REJECTED
    assert device_registry.async_get(stale_device.id) is not None
