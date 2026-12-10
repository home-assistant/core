"""The Home Assistant iOS integration."""

import probatio

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

DATA_YAML_CONFIGURED: HassKey[bool] = HassKey(f"{DOMAIN}_yaml_configured")

CONFIG_SCHEMA = probatio.Schema({DOMAIN: cv.match_all}, extra=probatio.ALLOW_EXTRA)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Home Assistant iOS integration."""
    if DOMAIN in config:
        hass.data[DATA_YAML_CONFIGURED] = True
        _create_issue(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up Home Assistant iOS from a config entry."""
    _create_issue(hass)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a config entry."""
    if not hass.data.get(DATA_YAML_CONFIGURED) and not (
        hass.config_entries.async_loaded_entries(DOMAIN)
    ):
        ir.async_delete_issue(hass, DOMAIN, DOMAIN)


def _create_issue(hass: HomeAssistant) -> None:
    """Create the integration removed repair issue."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        DOMAIN,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="integration_removed",
        translation_placeholders={
            "entries": f"/config/integrations/integration/{DOMAIN}",
        },
    )
