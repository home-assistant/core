"""Provides functionality to interact with radio frequency devices."""

from datetime import timedelta
import logging

from rf_protocols import ModulationType, RadioFrequencyCommand

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.typing import ConfigType

from . import websocket_api
from .config_flow_helpers import RadioFrequencyConsumerConfigFlow
from .const import DATA_COMPONENT, DOMAIN
from .entity import (
    RadioFrequencyDeviceClass,
    RadioFrequencyReceivedSignal,
    RadioFrequencyReceiverEntity,
    RadioFrequencyReceiverEntityDescription,
    RadioFrequencyTransmitterEntity,
    RadioFrequencyTransmitterEntityDescription,
)
from .helpers import (
    RadioFrequencyReceiverConsumerEntity,
    RadioFrequencyTransmitterConsumerEntity,
    async_get_receivers,
    async_get_transmitters,
    async_send_command,
    async_subscribe_receiver,
)

__all__ = [
    "DATA_COMPONENT",
    "DOMAIN",
    "ModulationType",
    "RadioFrequencyCommand",
    "RadioFrequencyConsumerConfigFlow",
    "RadioFrequencyDeviceClass",
    "RadioFrequencyReceivedSignal",
    "RadioFrequencyReceiverConsumerEntity",
    "RadioFrequencyReceiverEntity",
    "RadioFrequencyReceiverEntityDescription",
    "RadioFrequencyTransmitterConsumerEntity",
    "RadioFrequencyTransmitterEntity",
    "RadioFrequencyTransmitterEntityDescription",
    "async_get_receivers",
    "async_get_transmitters",
    "async_send_command",
    "async_subscribe_receiver",
]

_LOGGER = logging.getLogger(__name__)

ENTITY_ID_FORMAT = DOMAIN + ".{}"
PLATFORM_SCHEMA = cv.PLATFORM_SCHEMA
PLATFORM_SCHEMA_BASE = cv.PLATFORM_SCHEMA_BASE
SCAN_INTERVAL = timedelta(seconds=30)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the radio_frequency domain."""
    component = hass.data[DATA_COMPONENT] = EntityComponent[
        RadioFrequencyTransmitterEntity | RadioFrequencyReceiverEntity
    ](_LOGGER, DOMAIN, hass, SCAN_INTERVAL)
    await component.async_setup(config)

    websocket_api.async_setup(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""
    if not await hass.data[DATA_COMPONENT].async_setup_entry(entry):
        raise ConfigEntryError(
            translation_domain=HOMEASSISTANT_DOMAIN,
            translation_key="platform_setup_failed",
            translation_placeholders={"platform": entry.domain, "domain": DOMAIN},
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.data[DATA_COMPONENT].async_unload_entry(entry)
