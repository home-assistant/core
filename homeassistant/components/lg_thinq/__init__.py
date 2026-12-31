"""Support for LG ThinQ Connect device."""

import asyncio
from dataclasses import dataclass, field
import logging

from aiohttp import ClientError
from thinqconnect import ThinQApi, ThinQAPIException
from thinqconnect.devices.const import Location
from thinqconnect.integration import async_get_ha_bridge_list

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_COUNTRY,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.translation import async_get_translations

from .const import CONF_CONNECT_CLIENT_ID, DOMAIN, MQTT_SUBSCRIPTION_INTERVAL
from .coordinator import DATA_DELETED_DEVICE_RELOAD, DeviceDataUpdateCoordinator
from .mqtt import ThinQMQTT


@dataclass(kw_only=True)
class ThinqData:
    """A class that holds runtime data."""

    coordinators: dict[str, DeviceDataUpdateCoordinator] = field(default_factory=dict)
    location_names: dict[str, str] = field(default_factory=dict)
    mqtt_client: ThinQMQTT | None = None


type ThinqConfigEntry = ConfigEntry[ThinqData]

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.EVENT,
    Platform.FAN,
    Platform.HUMIDIFIER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VACUUM,
    Platform.WATER_HEATER,
]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ThinqConfigEntry) -> None:
    """Set up an entry."""
    entry.runtime_data = ThinqData()
    # Translate location labels before creating entities with location placeholders.
    translations = await async_get_translations(
        hass, hass.config.language, "common", {DOMAIN}
    )
    location_names = {
        location.value: translations.get(
            f"component.{DOMAIN}.common.location_{location.value}",
            location.value.replace("_", " ").capitalize(),
        )
        for location in Location
    }
    entry.runtime_data.location_names = location_names

    access_token = entry.data[CONF_ACCESS_TOKEN]
    client_id = entry.data[CONF_CONNECT_CLIENT_ID]
    country_code = entry.data[CONF_COUNTRY]

    thinq_api = ThinQApi(
        session=async_get_clientsession(hass),
        access_token=access_token,
        country_code=country_code,
        client_id=client_id,
    )

    # Setup coordinators and register devices.
    await async_setup_coordinators(hass, entry, thinq_api)

    # Set up MQTT connection before the platforms, as it can still raise
    # ConfigEntryNotReady and forwarded platforms would not be unloaded.
    await async_setup_mqtt(hass, entry, thinq_api, client_id)

    # Set up all platforms for this device/entry.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Clean up devices they are no longer in use.
    async_cleanup_device_registry(hass, entry)


async def async_setup_coordinators(
    hass: HomeAssistant,
    entry: ThinqConfigEntry,
    thinq_api: ThinQApi,
) -> None:
    """Set up coordinators and register devices."""
    # Get a list of ha bridge.
    try:
        bridge_list = await async_get_ha_bridge_list(thinq_api)
    except ThinQAPIException as exc:
        raise ConfigEntryNotReady(exc.message) from exc
    except (ClientError, TimeoutError) as exc:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_error",
        ) from exc

    if not bridge_list:
        _LOGGER.warning("No devices registered with the correct profile")
        return

    # Register every coordinator before refreshing any of them, so a
    # deleted WashTower detected during setup still marks its siblings.
    coordinators = [
        DeviceDataUpdateCoordinator(hass, entry, bridge) for bridge in bridge_list
    ]
    entry.runtime_data.coordinators.update(
        {coordinator.unique_id: coordinator for coordinator in coordinators}
    )
    await asyncio.gather(*(coordinator.async_refresh() for coordinator in coordinators))
    for coordinator in coordinators:
        _LOGGER.debug(
            "Setup device's coordinator: %s, model:%s",
            coordinator.device_name,
            coordinator.api.device.model_name,
        )


@callback
def async_cleanup_device_registry(hass: HomeAssistant, entry: ThinqConfigEntry) -> None:
    """Clean up device registry."""
    new_device_unique_ids = [
        coordinator.unique_id
        for coordinator in entry.runtime_data.coordinators.values()
    ]
    device_registry = dr.async_get(hass)
    existing_entries = dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    )

    # Remove devices that are no longer exist.
    for old_entry in existing_entries:
        # A device can carry identifiers from other integrations, so only
        # match the identifier registered by this integration.
        old_unique_id = next(
            (value for domain, value in old_entry.identifiers if domain == DOMAIN),
            None,
        )
        # Not one of our devices, leave it alone.
        if old_unique_id is None:
            continue
        if old_unique_id not in new_device_unique_ids:
            device_registry.async_remove_device(old_entry.id)
            _LOGGER.debug("Remove device_registry: device_id=%s", old_entry.id)


async def async_setup_mqtt(
    hass: HomeAssistant, entry: ThinqConfigEntry, thinq_api: ThinQApi, client_id: str
) -> None:
    """Set up MQTT connection."""
    mqtt_client = ThinQMQTT(hass, thinq_api, client_id, entry.runtime_data.coordinators)
    entry.runtime_data.mqtt_client = mqtt_client

    # Try to connect.
    try:
        result = await mqtt_client.async_connect()
    except (AttributeError, ThinQAPIException, TypeError, ValueError) as exc:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="failed_to_connect_mqtt",
            translation_placeholders={"error": str(exc)},
        ) from exc
    except (ClientError, TimeoutError) as exc:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="connection_error",
        ) from exc

    # Also runs when setup fails after this point, unlike async_unload_entry
    entry.async_on_unload(mqtt_client.async_disconnect)

    if not result:
        _LOGGER.error("Failed to set up mqtt connection")
        return

    # Ready to subscribe.
    await mqtt_client.async_start_subscribes()

    entry.async_on_unload(
        async_track_time_interval(
            hass,
            mqtt_client.async_refresh_subscribe,
            MQTT_SUBSCRIPTION_INTERVAL,
            cancel_on_shutdown=True,
        )
    )
    entry.async_on_unload(
        hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, mqtt_client.async_disconnect
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: ThinqConfigEntry) -> None:
    """Unload the entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ThinqConfigEntry) -> None:
    """Remove the entry."""
    # The reload cooldown outlives reloads in hass.data, so drop it here
    # instead of on unload.
    hass.data.get(DATA_DELETED_DEVICE_RELOAD, {}).pop(entry.entry_id, None)
