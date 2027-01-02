"""Test the init file for the Insteon component."""

from unittest.mock import AsyncMock, patch

from pyinsteon.address import Address
from pyinsteon.managers.device_id_manager import DeviceId
from pyinsteon.managers.utils import create_device
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import insteon
from homeassistant.components.insteon.const import CONF_DEV_PATH, DOMAIN, InsteonService
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .conftest import KEYPADLINC_ADDRESS
from .const import MOCK_USER_INPUT_PLM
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


@pytest.mark.parametrize("platforms", [[Platform.LIGHT]])
async def test_device_model(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    property_devices: MockDevices,
) -> None:
    """Test Insteon devices show their product name and model number."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    # The modem is registered directly, the KeypadLinc by its light entities
    for address in ("AA.AA.AA", KEYPADLINC_ADDRESS):
        device = property_devices[address]
        ha_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, address), config_entry.entry_id
        )
        assert ha_device is not None
        assert ha_device.model == device.description
        assert ha_device.model_id == device.model


async def test_device_model_unknown_product(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test a device with no product name or model number gets neither."""
    devices = MockDevices()
    await devices.async_load()
    # pyinsteon has no product name or model number for this category
    device = create_device(DeviceId(Address("77.77.77"), 0x13, 0x01, 0x00))
    devices._devices[device.address] = device
    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "async_connect", new=mock_successful_connection),
        patch.object(insteon, "async_close"),
        patch.object(insteon, "devices", new=devices),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        ha_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, "77.77.77"), config_entry.entry_id
        )
        assert ha_device is not None
        assert ha_device.model is None
        assert ha_device.model_id is None

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()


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
