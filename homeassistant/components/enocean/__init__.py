"""Support for EnOcean devices."""

from enocean_async import Gateway, SerialProtocol
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.typing import ConfigType

from .const import CONF_PROTOCOL, DOMAIN, SIGNAL_RECEIVE_MESSAGE, SIGNAL_SEND_MESSAGE

type EnOceanConfigEntry = ConfigEntry[Gateway]

CONFIG_SCHEMA = probatio.Schema(
    {DOMAIN: probatio.Schema({probatio.Required(CONF_DEVICE): cv.string})},
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the EnOcean component."""
    # support for text-based configuration (legacy)
    if DOMAIN not in config:
        return True

    if hass.config_entries.async_entries(DOMAIN):
        # We can only have one gateway. If there is already one in the config,
        # there is no need to import the yaml based config.
        return True

    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config[DOMAIN]
        )
    )

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Set up an EnOcean gateway for the given entry."""
    gateway = Gateway(
        port=config_entry.data[CONF_DEVICE],
        protocol=SerialProtocol(
            config_entry.data.get(CONF_PROTOCOL, SerialProtocol.ESP3)
        ),
    )

    gateway.add_erp1_received_callback(
        lambda packet: async_dispatcher_send(hass, SIGNAL_RECEIVE_MESSAGE, packet)
    )

    try:
        await gateway.start()
    except ConnectionError as err:
        await gateway.stop()
        raise ConfigEntryNotReady(f"Failed to start EnOcean gateway: {err}") from err

    config_entry.runtime_data = gateway

    # The module is the device through which the entry's devices are reached.
    # It is identified by the entry, so that a replaced module updates the same
    # device. An ESP2 module reports no EURID, so it has no serial number.
    version_info = gateway.version_info
    eurid = version_info.eurid if version_info is not None else None
    dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, config_entry.entry_id)},
        name=config_entry.title,
        serial_number=str(eurid) if eurid is not None else None,
        sw_version=(
            version_info.app_version.version_string
            if version_info is not None
            else None
        ),
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_SEND_MESSAGE, gateway.send_esp3_packet)
    )


async def async_unload_entry(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Unload EnOcean config entry: stop the gateway."""

    await config_entry.runtime_data.stop()
