"""Test the init file for the Insteon component."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from pyinsteon.address import Address
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import insteon
from homeassistant.components.insteon.const import (
    CONF_DEV_PATH,
    CONF_X10,
    DOMAIN,
    InsteonService,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .conftest import KEYPADLINC_ADDRESS
from .const import MOCK_USER_INPUT_PLM, MOCK_X10_CONFIG_1, MOCK_X10_CONFIG_2
from .mock_devices import MockDevices


async def mock_successful_connection(*args, **kwargs):
    """Return a successful connection."""
    return True


async def mock_failed_connection(*args, **kwargs):
    """Return a failed connection."""
    raise ConnectionError("Connection failed")


async def test_setup_entry(hass: HomeAssistant) -> None:
    """Test setting up the entry."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_successful_connection),
        patch.object(insteon, "async_close") as mock_close,
        patch.object(insteon, "devices", new=MockDevices()),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert insteon.devices.async_save.call_count == 1
        assert mock_close.called


async def test_setup_entry_failed_connection(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setting up the entry with a failed connection."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_failed_connection),
        patch.object(insteon, "devices", new=MockDevices(connected=False)),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)
        assert "Could not connect to Insteon modem" in caplog.text


async def test_import_frontend_dev_url(hass: HomeAssistant) -> None:
    """Test importing a dev_url config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_USER_INPUT_PLM, options={CONF_DEV_PATH: "/some/path"}
    )
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_successful_connection),
        patch.object(insteon, "async_close") as mock_close,
        patch.object(insteon, "devices", new=MockDevices()),
        patch.object(
            insteon.api, "async_register_insteon_frontend", new=AsyncMock()
        ) as mock_register_frontend,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        mock_register_frontend.assert_awaited_once_with(hass, "/some/path")
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert insteon.devices.async_save.call_count == 1
        assert mock_close.called


async def test_action_not_loaded(hass: HomeAssistant) -> None:
    """Test calling an action when the config entry is not loaded."""
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_failed_connection),
        patch.object(insteon, "devices", new=MockDevices(connected=False)),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    with pytest.raises(ServiceValidationError, match="Insteon is not loaded"):
        await hass.services.async_call(
            DOMAIN, InsteonService.PRINT_IM_ALL_LINK_DATABASE, {}, blocking=True
        )


async def _remove_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    address: str,
) -> dict[str, Any]:
    """Delete an Insteon device the way the device page does."""
    assert await async_setup_component(hass, "config", {})
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, address)}
    )
    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "config/device_registry/remove", "device_id": device.id}
    )
    return await ws_client.receive_json()


async def test_remove_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    property_devices: MockDevices,
) -> None:
    """Test deleting a device removes its links with the modem only."""
    property_devices.async_remove_device = AsyncMock()

    response = await _remove_device(
        hass, hass_ws_client, device_registry, KEYPADLINC_ADDRESS
    )

    assert response["success"]

    property_devices.async_remove_device.assert_awaited_once_with(
        address=Address(KEYPADLINC_ADDRESS), force=False, remove_all_refs=False
    )
    property_devices.async_save.assert_awaited_once()
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, KEYPADLINC_ADDRESS),
            hass.config_entries.async_entries(DOMAIN)[0].entry_id,
        )
        is None
    )


async def test_remove_modem(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    property_devices: MockDevices,
) -> None:
    """Test the modem can't be deleted."""
    property_devices.async_remove_device = AsyncMock()

    response = await _remove_device(
        hass, hass_ws_client, device_registry, str(property_devices.modem.address)
    )

    assert not response["success"]
    assert response["error"]["message"] == (
        "Failed to remove device entry, rejected by integration"
    )

    property_devices.async_remove_device.assert_not_awaited()


async def test_remove_x10_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    property_devices: MockDevices,
) -> None:
    """Test deleting an X10 device removes only it from the configuration."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_X10: [MOCK_X10_CONFIG_1, MOCK_X10_CONFIG_2]}
    )
    property_devices.pop = MagicMock()

    response = await _remove_device(hass, hass_ws_client, device_registry, "X10.C.01")

    assert response["success"]
    assert config_entry.options[CONF_X10] == [MOCK_X10_CONFIG_2]
    property_devices.pop.assert_called_once_with("X10.C.01")
