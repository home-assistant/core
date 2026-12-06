"""The OpenEMS integration."""

import asyncio
from functools import partial
import logging
from typing import Any

from openems_client.client import OpenEMSClient
from openems_client.exceptions import (
    OpenEMSAuthError,
    OpenEMSConnectionError,
    OpenEMSError,
)
from openems_client.helpers import base_hostname
from openems_client.openems import OpenEMSBackend, OpenEMSComponent

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_device_registry_updated_event

from . import const as c
from .helpers import (
    OpenEMSConfigEntry,
    RuntimeData,
    component_device,
    component_identifier,
    component_store,
    map_user_input,
)

_LOGGER = logging.getLogger(__name__)

# seconds between checks of a cached edge configuration which failed
_CHECK_RETRY_INTERVAL = 60


_PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OpenEMSConfigEntry,
) -> None:
    """Set up OpenEMS from a config entry."""
    client = OpenEMSClient(
        map_user_input(dict(config_entry.data)), async_get_clientsession(hass)
    )
    edge_id = config_entry.data[c.CONF_EDGE]
    placeholders = {"host": str(client.host)}

    # the client closes the connection on failure
    try:
        await client.connect()
    except OpenEMSAuthError as ex:
        raise ConfigEntryError(
            translation_domain=c.DOMAIN,
            translation_key="invalid_auth",
            translation_placeholders=placeholders,
        ) from ex
    except OpenEMSConnectionError as ex:
        raise ConfigEntryNotReady(
            translation_domain=c.DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders=placeholders,
        ) from ex
    except OpenEMSError as ex:
        raise ConfigEntryNotReady(
            translation_domain=c.DOMAIN,
            translation_key="login_failed",
            translation_placeholders=placeholders,
        ) from ex
    # also called when the setup fails, a no-op once the backend took over the connection
    config_entry.async_on_unload(client.close)

    # the address may lead to another edge now, check it before the cache is used
    try:
        hostname = await client.read_edge_hostname(edge_id)
    except OpenEMSError as ex:
        raise ConfigEntryNotReady(
            translation_domain=c.DOMAIN,
            translation_key="cannot_read_configuration",
            translation_placeholders=placeholders,
        ) from ex
    # devices and entities are identified by the hostname, keep them on a change
    if hostname != config_entry.unique_id:
        _async_create_hostname_issue(hass, config_entry, hostname)
        raise ConfigEntryError(
            translation_domain=c.DOMAIN,
            translation_key="hostname_changed",
            translation_placeholders={
                "hostname": base_hostname(str(config_entry.unique_id)),
                "new_hostname": base_hostname(hostname),
            },
        )
    ir.async_delete_issue(hass, c.DOMAIN, _hostname_issue_id(config_entry))

    # Read the edge configuration only if there is no cached one yet,
    # a cached one is checked in the background after the setup.
    store = component_store(hass, config_entry.entry_id)
    components = await store.async_load()
    cached = components is not None
    if components is None:
        try:
            components = await client.read_edge_config(edge_id)
        except OpenEMSError as ex:
            raise ConfigEntryNotReady(
                translation_domain=c.DOMAIN,
                translation_key="cannot_read_configuration",
                translation_placeholders=placeholders,
            ) from ex
        await store.async_save(components)

    backend = client.create_backend(edge_id, components)
    # also called when the setup fails, after unloading the platforms otherwise
    config_entry.async_on_unload(backend.stop)

    async def _async_stop_backend(event: Event) -> None:
        await backend.stop()

    # entries are not unloaded when Home Assistant stops
    config_entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_backend)
    )

    device_registry = dr.async_get(hass)
    edge_device_entry: dr.DeviceEntry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(c.DOMAIN, backend.the_edge.hostname)},
        name=backend.the_edge.hostname,
        manufacturer=backend.the_edge.manufacturer,
    )

    @callback
    def _update_sw_version() -> None:
        if (version := backend.the_edge.version) is not None:
            device_registry.async_update_device(
                edge_device_entry.id, sw_version=version
            )

    config_entry.async_on_unload(
        backend.the_edge.add_version_listener(_update_sw_version)
    )

    component_device_ids: list[str] = []
    enabled_components: list[OpenEMSComponent] = []
    for component in backend.the_edge.components.values():
        # disabled_by only applies to new devices, existing ones keep their state
        component_device_entry: dr.DeviceEntry = device_registry.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            disabled_by=(
                None
                if component.has_primary_channels
                else dr.DeviceEntryDisabler.INTEGRATION
            ),
            **component_device(edge_device_entry.id, component).as_dict(),
        )
        # a component may gain primary channels, eg with a newer library version
        if (
            component.has_primary_channels
            and component_device_entry.disabled_by is dr.DeviceEntryDisabler.INTEGRATION
            and (
                enabled_entry := device_registry.async_update_device(
                    component_device_entry.id, disabled_by=None
                )
            )
        ):
            component_device_entry = enabled_entry
        if not component_device_entry.disabled:
            enabled_components.append(component)
        component_device_ids.append(component_device_entry.id)

    current_device_ids = {edge_device_entry.id, *component_device_ids}
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    ):
        if device_entry.id not in current_device_ids:
            device_registry.async_remove_device(device_entry.id)

    config_entry.runtime_data = RuntimeData(
        backend=backend,
        edge_device_id=edge_device_entry.id,
        enabled_components=enabled_components,
    )

    await hass.config_entries.async_forward_entry_setups(config_entry, _PLATFORMS)

    entity_registry = er.async_get(hass)

    # Core disables the entities of a disabled device and reloads the entry when it
    # enables them again. Reload when core won't: the device has no entities yet, or
    # only entities which stay disabled, e.g. non-primary channels.
    @callback
    def _handle_component_device_update(
        event: Event[dr.EventDeviceRegistryUpdatedData],
    ) -> None:
        if (
            event.data["action"] == "update"
            and "disabled_by" in event.data["changes"]
            and (device_entry := device_registry.async_get(event.data["device_id"]))
            and not device_entry.disabled
            and not any(
                entity_entry.disabled_by in (None, er.RegistryEntryDisabler.DEVICE)
                for entity_entry in er.async_entries_for_device(
                    entity_registry, device_entry.id, include_disabled_entities=True
                )
            )
        ):
            hass.config_entries.async_schedule_reload(config_entry.entry_id)

    config_entry.async_on_unload(
        async_track_device_registry_updated_event(
            hass, component_device_ids, _handle_component_device_update
        )
    )

    # the library stops reconnecting when the login is rejected, e.g. after a password
    # change; the reload then fails the setup with the rejected login
    backend.start(
        auth_failed_callback=partial(
            hass.config_entries.async_schedule_reload, config_entry.entry_id
        )
    )

    if cached:
        config_entry.async_create_background_task(
            hass,
            _async_check_edge_components(hass, config_entry, client, components),
            "openems check edge configuration",
        )


def _hostname_issue_id(config_entry: OpenEMSConfigEntry) -> str:
    return f"hostname_changed_{config_entry.entry_id}"


@callback
def _async_create_hostname_issue(
    hass: HomeAssistant, config_entry: OpenEMSConfigEntry, new_hostname: str
) -> None:
    """Ask the user to resolve a hostname which differs from the one of the entry."""
    ir.async_create_issue(
        hass,
        c.DOMAIN,
        _hostname_issue_id(config_entry),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="hostname_changed",
        translation_placeholders={
            "title": config_entry.title,
            "hostname": base_hostname(str(config_entry.unique_id)),
            "new_hostname": base_hostname(new_hostname),
        },
    )


async def _async_check_edge_components(
    hass: HomeAssistant,
    config_entry: OpenEMSConfigEntry,
    client: OpenEMSClient,
    cached: dict[str, Any],
) -> None:
    """Read the edge configuration again, save it and reload if it changed."""
    backend: OpenEMSBackend = config_entry.runtime_data.backend
    failed = False
    while True:
        try:
            components, change = await client.check_edge_config(
                config_entry.data[c.CONF_EDGE], cached
            )
        except OpenEMSError as err:
            _LOGGER.log(
                logging.DEBUG if failed else logging.WARNING,
                "Cannot check the configuration of edge %s, retrying: %s",
                backend.the_edge.hostname,
                err,
            )
            failed = True
            await asyncio.sleep(_CHECK_RETRY_INTERVAL)
        else:
            break
    if change.hostname is not None:
        # the setup reads the configuration again and refuses the new hostname
        _LOGGER.warning(
            "Edge %s reports the hostname %s now, not setting it up again",
            backend.the_edge.hostname,
            change.hostname,
        )
        await component_store(hass, config_entry.entry_id).async_remove()
        hass.config_entries.async_schedule_reload(config_entry.entry_id)
        return
    if components == cached:
        return
    await component_store(hass, config_entry.entry_id).async_save(components)
    if change:
        _LOGGER.info(
            "Configuration of edge %s changed (added: %s, removed: %s, changed: %s), "
            "reloading",
            backend.the_edge.hostname,
            sorted(change.added),
            sorted(change.removed),
            sorted(change.changed),
        )
        hass.config_entries.async_schedule_reload(config_entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, config_entry: OpenEMSConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, _PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, config_entry: OpenEMSConfigEntry
) -> None:
    """Remove the cached edge configuration of a removed config entry."""
    await component_store(hass, config_entry.entry_id).async_remove()
    ir.async_delete_issue(hass, c.DOMAIN, _hostname_issue_id(config_entry))


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: OpenEMSConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Handle user request to remove a (stale) device."""
    # without a running setup there is no edge configuration to compare with
    if entry.state is not ConfigEntryState.LOADED:
        return False
    edge = entry.runtime_data.backend.the_edge
    if (c.DOMAIN, edge.hostname) in device_entry.identifiers:
        return False
    return not any(
        component_identifier(component) in device_entry.identifiers
        for component in edge.components.values()
    )
