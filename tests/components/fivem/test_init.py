"""Test the FiveM integration setup."""

from unittest.mock import MagicMock, patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.fivem.config_flow import DEFAULT_PORT
from homeassistant.components.fivem.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


async def test_numeric_server_version(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test a numeric server version is stored as string in the device registry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "fivem.dummyserver.com", CONF_PORT: DEFAULT_PORT},
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "fivem.fivem.FiveM.get_info_raw",
            return_value={
                "server": "FXServer-dummy v0.0.0.DUMMY linux",
                "vars": {"gamename": "gta5"},
                "version": 123456789,
            },
        ),
        patch(
            "fivem.fivem.FiveM.get_server",
            return_value=MagicMock(players=[], resources=[], max_players=32),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device
    assert device.sw_version == "123456789"
