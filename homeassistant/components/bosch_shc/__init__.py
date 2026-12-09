"""The Bosch Smart Home Controller integration."""

import logging
from typing import TYPE_CHECKING

from boschshcpy import SHCSession
from boschshcpy.exceptions import SHCAuthenticationError, SHCConnectionError

from homeassistant.components.zeroconf import async_get_instance
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import CONF_SSL_CERTIFICATE, CONF_SSL_KEY, DOMAIN
from .entity import light_attached_child_lock_suffix

PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
    Platform.VALVE,
]

_LOGGER = logging.getLogger(__name__)

LIGHT_ATTACHED_MODEL = "MICROMODULE_LIGHT_ATTACHED"


type BoschConfigEntry = ConfigEntry[SHCSession]


async def async_setup_entry(hass: HomeAssistant, entry: BoschConfigEntry) -> None:
    """Set up Bosch SHC from a config entry."""
    data = entry.data

    zeroconf = await async_get_instance(hass)
    try:
        session = await hass.async_add_executor_job(
            SHCSession,
            data[CONF_HOST],
            data[CONF_SSL_CERTIFICATE],
            data[CONF_SSL_KEY],
            False,
            zeroconf,
        )
    except SHCAuthenticationError as err:
        raise ConfigEntryAuthFailed from err
    except SHCConnectionError as err:
        raise ConfigEntryNotReady from err

    shc_info = session.information
    if TYPE_CHECKING:
        assert shc_info is not None and shc_info.unique_id is not None
    if shc_info.updateState.name == "UPDATE_AVAILABLE":
        _LOGGER.warning("Please check for software updates in the Bosch Smart Home App")

    entry.runtime_data = session

    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, shc_info.unique_id)},
        identifiers={(DOMAIN, shc_info.unique_id)},
        manufacturer="Bosch",
        name=entry.title,
        model="SmartHomeController",
        sw_version=shc_info.version,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def stop_polling(event):
        """Stop polling service."""
        await hass.async_add_executor_job(session.stop_polling)

    await hass.async_add_executor_job(session.start_polling)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_polling)
    )


async def async_unload_entry(hass: HomeAssistant, entry: BoschConfigEntry) -> None:
    """Unload a config entry."""
    await hass.async_add_executor_job(entry.runtime_data.stop_polling)

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: BoschConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1 and entry.minor_version < 2:
        device_registry = dr.async_get(hass)
        entity_registry = er.async_get(hass)

        @callback
        def _migrate_unique_id(
            entity_entry: er.RegistryEntry,
        ) -> dict[str, str] | None:
            """Give a shared Light Control II child lock its channel's unique ID.

            All channels of a Light/shutter control II module used to share
            ``{serial}_child_lock``, so only one of them got an entity. Move
            that entity to the unique ID of the channel whose device it is
            attached to, so it keeps its entity ID and history.
            """
            if (
                entity_entry.domain != Platform.SWITCH
                or not entity_entry.unique_id.endswith("_child_lock")
                or entity_entry.device_id is None
                or not isinstance(
                    device := device_registry.async_get(entity_entry.device_id),
                    dr.DeviceEntry,
                )
                or device.model != LIGHT_ATTACHED_MODEL
                or (
                    device_id := next(
                        (
                            identifier
                            for domain, identifier in device.identifiers
                            if domain == DOMAIN
                        ),
                        None,
                    )
                )
                is None
            ):
                return None
            suffix = light_attached_child_lock_suffix(device_id)
            if suffix == "child_lock" or entity_entry.unique_id.endswith(f"_{suffix}"):
                return None
            serial = entity_entry.unique_id.removesuffix("_child_lock")
            new_unique_id = f"{serial}_{suffix}"
            if entity_registry.async_get_entity_id(
                Platform.SWITCH, DOMAIN, new_unique_id
            ):
                return None
            return {"new_unique_id": new_unique_id}

        await er.async_migrate_entries(hass, entry.entry_id, _migrate_unique_id)
        hass.config_entries.async_update_entry(entry, minor_version=2)
