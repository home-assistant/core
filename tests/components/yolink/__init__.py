"""Tests for the yolink integration."""

from typing import Any
from unittest.mock import MagicMock

from pytest_homeassistant.common import MockConfigEntry
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.yolink.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util


async def setup_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    home: MagicMock,
    device_type: str,
    state: dict[str, Any],
) -> tuple[MagicMock, str]:
    """Set up a real device backed by a mocked YoLink client."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000",
        data={"state": state, "reportAt": dt_util.utcnow().isoformat()},
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="device", name="Device", token="token", type=device_type
        ),
        client,
    )
    home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = dr.async_get(hass)
    device_entry = registry.async_get_device_by_identifier(
        (DOMAIN, device.id), entry.entry_id
    )
    assert device_entry is not None
    client.execute.reset_mock()
    return client, device_entry.id
