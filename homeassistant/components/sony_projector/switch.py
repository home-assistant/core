"""Support for Sony projectors via SDCP network control."""

import logging
from typing import Any, override

import probatio
import pysdcp

from homeassistant.components.switch import (
    PLATFORM_SCHEMA as SWITCH_PLATFORM_SCHEMA,
    SwitchEntity,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import SonyProjectorConfigEntry
from .const import DEFAULT_NAME, DOMAIN
from .issue import async_create_deprecated_yaml_issue, async_create_import_failed_issue

_LOGGER = logging.getLogger(__name__)

PLATFORM_SCHEMA = SWITCH_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import the YAML platform into a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=config
    )

    if (
        result["type"] is FlowResultType.ABORT
        and result["reason"] != "already_configured"
    ):
        async_create_import_failed_issue(hass, config)
        return

    async_create_deprecated_yaml_issue(hass)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SonyProjectorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the projector switch from a config entry."""
    async_add_entities([SonyProjector(entry.runtime_data, entry)], True)


class SonyProjector(SwitchEntity):
    """Represents a Sony Projector as a switch."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self, sdcp_connection: pysdcp.Projector, entry: SonyProjectorConfigEntry
    ) -> None:
        """Init of the Sony projector."""
        self._sdcp = sdcp_connection
        self._attr_available = False
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer="Sony",
            name=entry.title,
        )

    def update(self) -> None:
        """Get the latest state from the projector."""
        try:
            self._attr_is_on = self._sdcp.get_power()
            self._attr_available = True
        except ConnectionRefusedError:
            _LOGGER.error("Projector connection refused")
            self._attr_available = False

    def _set_power(self, *, on: bool) -> None:
        """Send a power command to the projector."""
        try:
            self._sdcp.set_power(on)
        # pySDCP raises bare Exception for timeouts and projector error replies.
        except Exception as err:
            _LOGGER.debug("Full exception:", exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="set_power_failed"
            ) from err
        self._attr_is_on = on

    @override
    def turn_on(self, **kwargs: Any) -> None:
        """Turn the projector on."""
        _LOGGER.debug("Powering on projector '%s'", self.entity_id)
        self._set_power(on=True)
        _LOGGER.debug("Powered on successfully")

    @override
    def turn_off(self, **kwargs: Any) -> None:
        """Turn the projector off."""
        _LOGGER.debug("Powering off projector '%s'", self.entity_id)
        self._set_power(on=False)
        _LOGGER.debug("Powered off successfully")
