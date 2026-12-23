"""Tests for the Picnic integration setup."""

import re
from unittest.mock import MagicMock, patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.picnic.const import CONF_PICNIC_DEVICE_ID, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_COUNTRY_CODE
from homeassistant.core import HomeAssistant


async def test_migrate_entry_adds_device_id(
    hass: HomeAssistant, mock_picnic_api: MagicMock
) -> None:
    """Test entries without a device ID get their own one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ACCESS_TOKEN: "x-original-picnic-auth-token",
            CONF_COUNTRY_CODE: "NL",
        },
        unique_id="295-6y3-1nf4",
        minor_version=1,
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.picnic.PicnicAPI", return_value=mock_picnic_api
    ) as picnic_api_cls:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    device_id = entry.data[CONF_PICNIC_DEVICE_ID]
    assert re.fullmatch(r"[0-9A-F]{16}", device_id)
    picnic_api_cls.assert_called_once_with(
        auth_token="x-original-picnic-auth-token",
        country_code="NL",
        device_id=device_id,
    )
