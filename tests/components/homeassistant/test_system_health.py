"""The tests for homeassistant system health."""

from unittest.mock import patch

from pytest_homeassistant.common import get_system_health_info

from homeassistant.components.homeassistant.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_system_health_info(hass: HomeAssistant) -> None:
    """Test system health info."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    with patch(
        "homeassistant.components.homeassistant.system_health.system_info.async_get_system_info",
        return_value={
            "version": "2026.12.0",
            "installation_type": "Home Assistant Core",
            "dev": False,
            "hassio": False,
            "docker": False,
            "container_arch": "unknown",
            "user": "homeassistant",
            "virtualenv": True,
            "python_version": "3.14.0",
            "os_name": "Linux",
            "os_version": "6.0",
            "arch": "x86_64",
            "timezone": "UTC",
        },
    ):
        info = await get_system_health_info(hass, DOMAIN)

    assert info == {
        "version": "core-2026.12.0",
        "installation_type": "Home Assistant Core",
        "dev": False,
        "hassio": False,
        "docker": False,
        "container_arch": "unknown",
        "user": "homeassistant",
        "virtualenv": True,
        "python_version": "3.14.0",
        "os_name": "Linux",
        "os_version": "6.0",
        "arch": "x86_64",
        "timezone": "UTC",
        "config_dir": hass.config.config_dir,
    }
