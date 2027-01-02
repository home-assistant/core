"""The devolo_home_control integration."""

import asyncio
from collections.abc import Mapping
import logging
from typing import Any

from devolo_home_control_api.exceptions.gateway import GatewayOfflineError
from devolo_home_control_api.homecontrol import HomeControl
from devolo_home_control_api.mydevolo import Mydevolo
from requests.exceptions import RequestException

from homeassistant.components import zeroconf
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.device_registry import AnyDeviceEntry

from .const import DOMAIN, PLATFORMS

type DevoloHomeControlConfigEntry = ConfigEntry[list[HomeControl]]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: DevoloHomeControlConfigEntry
) -> None:
    """Set up the devolo account from a config entry."""
    mydevolo = configure_mydevolo(entry.data)

    try:
        gateway_ids = await hass.async_add_executor_job(
            check_mydevolo_and_get_gateway_ids, mydevolo
        )
    except RequestException as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="mydevolo_connection_failed",
        ) from err

    def shutdown(event: Event) -> None:
        for gateway in entry.runtime_data:
            gateway.websocket_disconnect(
                f"websocket disconnect requested by {EVENT_HOMEASSISTANT_STOP}"
            )

    # Listen when EVENT_HOMEASSISTANT_STOP is fired
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown)
    )

    zeroconf_instance = await zeroconf.async_get_instance(hass)
    entry.runtime_data = []
    offline_gateways = await hass.async_add_executor_job(
        connect_gateways, entry.runtime_data, gateway_ids, mydevolo, zeroconf_instance
    )
    if len(gateway_ids) == offline_gateways:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_failed",
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: DevoloHomeControlConfigEntry
) -> None:
    """Unload a config entry."""
    try:
        await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    finally:
        await asyncio.gather(
            *(
                hass.async_add_executor_job(gateway.websocket_disconnect)
                for gateway in entry.runtime_data
            )
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: DevoloHomeControlConfigEntry,
    device_entry: AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    return True


def configure_mydevolo(conf: Mapping[str, Any]) -> Mydevolo:
    """Configure mydevolo."""
    mydevolo = Mydevolo()
    mydevolo.user = conf[CONF_USERNAME]
    mydevolo.password = conf[CONF_PASSWORD]
    return mydevolo


def check_mydevolo_and_get_gateway_ids(mydevolo: Mydevolo) -> list[str]:
    """Check credentials and return user's gateway IDs.

    Raises if mydevolo is in maintenance mode.
    """
    if not mydevolo.credentials_valid():
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
        )
    if mydevolo.maintenance():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="maintenance",
        )

    return mydevolo.get_gateway_ids()


def connect_gateways(
    gateways: list[HomeControl],
    gateway_ids: list[str],
    mydevolo: Mydevolo,
    zeroconf_instance: zeroconf.HaZeroconf,
) -> int:
    """Connect to the gateways and return the number of offline gateways.

    Each connected gateway is added to *gateways* right away, so a shutdown
    during setup can disconnect it.
    """
    offline_gateways = 0
    for gateway_id in gateway_ids:
        try:
            gateways.append(
                HomeControl(
                    gateway_id=gateway_id,
                    mydevolo_instance=mydevolo,
                    zeroconf_instance=zeroconf_instance,
                )
            )
        except GatewayOfflineError:
            offline_gateways += 1
            _LOGGER.info("Central unit %s cannot be reached locally", gateway_id)
    return offline_gateways
