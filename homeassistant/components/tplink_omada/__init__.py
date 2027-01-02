"""The TP-Link Omada integration."""

import asyncio
from contextlib import suppress
import logging

from tplink_omada_client import OmadaSite
from tplink_omada_client.devices import OmadaListDevice
from tplink_omada_client.exceptions import (
    ConnectionFailed,
    LoginFailed,
    OmadaClientException,
    UnsupportedControllerVersion,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.typing import ConfigType

from .config_flow import CONF_SITE, create_omada_client
from .const import CONF_ENABLE_DEVICE_TRACKERS, DOMAIN
from .controller import OmadaSiteController
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)
_CLIENT_SETUP_RETRY_DELAY = 30
_MAX_CLIENT_SETUP_RETRY_DELAY = 180

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.DEVICE_TRACKER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type OmadaConfigEntry = ConfigEntry[OmadaSiteController]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up TP-Link Omada integration."""
    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: OmadaConfigEntry) -> None:
    """Set up TP-Link Omada from a config entry."""

    try:
        client = await create_omada_client(hass, entry.data)
        await client.login()

    except LoginFailed as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="auth_failed",
        ) from ex
    except UnsupportedControllerVersion as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="unsupported_controller",
        ) from ex
    except ConnectionFailed as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from ex

    except OmadaClientException as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="unexpected_error",
        ) from ex

    site_client = await client.get_site_client(OmadaSite("", entry.data[CONF_SITE]))
    controller = OmadaSiteController(hass, entry, client, site_client)

    entry.runtime_data = controller

    await controller.initialize_first_refresh()

    _remove_old_devices(
        hass,
        entry,
        controller.devices_coordinator.data,
        controller.controller_status_coordinator.data.mac,
    )

    enable_device_trackers = entry.options.get(CONF_ENABLE_DEVICE_TRACKERS, True)
    if not enable_device_trackers:
        _detach_client_trackers(hass, entry)

    await hass.config_entries.async_forward_entry_setups(
        entry,
        [platform for platform in PLATFORMS if platform is not Platform.DEVICE_TRACKER],
    )

    if enable_device_trackers and not await _async_setup_device_trackers(hass, entry):
        controller.device_tracker_setup_task = entry.async_create_background_task(
            hass,
            _async_retry_device_trackers(hass, entry),
            "Omada device tracker setup retry",
        )


async def _async_setup_device_trackers(
    hass: HomeAssistant, entry: OmadaConfigEntry
) -> bool:
    """Load trackers if the client queries succeed."""
    controller = entry.runtime_data
    if not await controller.async_refresh_clients():
        return False

    await hass.config_entries.async_forward_entry_setups(
        entry, [Platform.DEVICE_TRACKER]
    )
    controller.device_trackers_loaded = True
    return True


async def _async_retry_device_trackers(
    hass: HomeAssistant, entry: OmadaConfigEntry
) -> None:
    """Retry loading trackers without affecting the equipment platforms."""
    retry_delay = _CLIENT_SETUP_RETRY_DELAY
    while True:
        await asyncio.sleep(retry_delay)
        if await _async_setup_device_trackers(hass, entry):
            return
        retry_delay = min(
            retry_delay + _CLIENT_SETUP_RETRY_DELAY, _MAX_CLIENT_SETUP_RETRY_DELAY
        )


async def async_unload_entry(hass: HomeAssistant, entry: OmadaConfigEntry) -> None:
    """Unload a config entry."""
    controller = entry.runtime_data
    # Stop client setup before it can forward a platform during unload.
    if (task := controller.device_tracker_setup_task) and not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    await hass.config_entries.async_unload_platforms_or_raise(
        entry,
        [
            platform
            for platform in PLATFORMS
            if platform is not Platform.DEVICE_TRACKER
            or controller.device_trackers_loaded
        ],
    )


@callback
def _detach_client_trackers(hass: HomeAssistant, entry: OmadaConfigEntry) -> None:
    """Remove client-only devices while preserving tracker settings."""
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    client_device_ids = set()
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (
            entity.domain == Platform.DEVICE_TRACKER
            and entity.platform == DOMAIN
            and entity.unique_id.startswith(f"scanner_{entry.data[CONF_SITE]}_")
            and entity.device_id is not None
        ):
            client_device_ids.add(entity.device_id)
            entity_registry.async_update_entity(entity.entity_id, device_id=None)

    for device_id in client_device_ids:
        if (
            (device := device_registry.async_get(device_id)) is not None
            and device.config_entry_id == entry.entry_id
            and not any(domain == DOMAIN for domain, _ in device.identifiers)
            and not er.async_entries_for_device(
                entity_registry, device_id, include_disabled_entities=True
            )
        ):
            device_registry.async_remove_device(device_id)


def _remove_old_devices(
    hass: HomeAssistant,
    entry: OmadaConfigEntry,
    omada_devices: dict[str, OmadaListDevice],
    controller_mac: str,
) -> None:
    device_registry = dr.async_get(hass)

    for registered_device in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        mac = next(
            (i[1] for i in registered_device.identifiers if i[0] == DOMAIN), None
        )
        if mac and mac != controller_mac and mac not in omada_devices:
            device_registry.async_remove_device(registered_device.id)


async def async_migrate_entry(hass: HomeAssistant, entry: OmadaConfigEntry) -> None:
    """Migrate old config entry to a new format."""

    if entry.version == 1:
        # Migrate unique_id from controller_id to controller_id_site_id
        # to allow multiple sites per controller to be set up independently.
        _LOGGER.debug(
            "Migrating tplink_omada config entry from version %s.%s",
            entry.version,
            entry.minor_version,
        )

        hass.config_entries.async_update_entry(
            entry,
            unique_id=f"{entry.unique_id}_{entry.data[CONF_SITE]}",
            version=2,
        )
