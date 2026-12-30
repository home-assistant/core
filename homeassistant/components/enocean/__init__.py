"""Support for EnOcean devices."""

from typing import TYPE_CHECKING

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

from .const import (
    CONF_PROTOCOL,
    DOMAIN,
    PLATFORMS,
    SIGNAL_DEVICE_ADDED,
    SIGNAL_DEVICE_UPDATED,
    SIGNAL_RECEIVE_MESSAGE,
    SIGNAL_SEND_MESSAGE,
    SUBENTRY_TYPE_DEVICE,
)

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
    # Also stops the gateway if the rest of the setup fails
    config_entry.async_on_unload(gateway.stop)

    # Identified by the entry, so a replaced module updates the same device
    version_info = gateway.version_info
    if TYPE_CHECKING:
        assert version_info is not None
    eurid = version_info.eurid
    dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, config_entry.entry_id)},
        name=config_entry.title,
        serial_number=str(eurid) if eurid is not None else None,
        sw_version=version_info.app_version.version_string,
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_SEND_MESSAGE, gateway.send_esp3_packet)
    )
    # Before the platforms are set up: a device added in the meantime is announced
    config_entry.async_on_unload(
        config_entry.add_update_listener(_async_update_listener)
    )

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)


async def _async_update_listener(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Tell the platforms about the devices of the entry.

    A device that was added gets its entities without a reload, which would
    close and open the serial port. The platforms skip the devices they know;
    their entities take the new title of a renamed device.
    """
    for subentry in config_entry.get_subentries_of_type(SUBENTRY_TYPE_DEVICE):
        async_dispatcher_send(hass, SIGNAL_DEVICE_ADDED, subentry)
        async_dispatcher_send(
            hass, SIGNAL_DEVICE_UPDATED.format(subentry.subentry_id), subentry
        )


async def async_unload_entry(
    hass: HomeAssistant, config_entry: EnOceanConfigEntry
) -> None:
    """Unload EnOcean config entry; the gateway is stopped when it is unloaded."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)
