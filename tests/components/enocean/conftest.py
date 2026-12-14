"""Fixtures for EnOcean integration tests."""

from collections.abc import Generator
from typing import Final
from unittest.mock import Mock, patch

from enocean_async.protocol.erp1.telegram import ERP1Telegram
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.enocean.const import DOMAIN
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant

from . import GATEWAY_EURID, GATEWAY_VERSION_INFO, TelegramReceiver

ENTRY_CONFIG: Final[dict[str, str]] = {
    CONF_DEVICE: "/dev/ttyUSB0",
}


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="device_chip_id",
        data=ENTRY_CONFIG,
    )


@pytest.fixture
def mock_gateway_class() -> Generator[Mock]:
    """Return the mocked EnOcean gateway class."""
    with patch(
        "homeassistant.components.enocean.Gateway", autospec=True
    ) as gateway_class:
        # as an ESP3 module reports itself after the gateway has started
        gateway_class.return_value.device_address = GATEWAY_EURID
        gateway_class.return_value.version_info = GATEWAY_VERSION_INFO
        yield gateway_class


@pytest.fixture
def mock_gateway(mock_gateway_class: Mock) -> Mock:
    """Return a mocked EnOcean gateway."""
    return mock_gateway_class.return_value


@pytest.fixture
async def receive_telegram(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_gateway: Mock
) -> TelegramReceiver:
    """Set up the integration and return a function simulating a received telegram."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    callback = mock_gateway.add_erp1_received_callback.call_args.args[0]

    async def _receive(telegram: ERP1Telegram) -> None:
        callback(telegram)
        await hass.async_block_till_done()

    return _receive
