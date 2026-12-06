"""Mitsubishi Comfort integration for Home Assistant."""

import asyncio
import logging
from typing import Any

from mitsubishi_comfort import (
    DeviceInfo,
    IndoorUnit,
    KumoStation,
    MitsubishiCloudAccount,
)
from mitsubishi_comfort.exceptions import AuthenticationError, DeviceConnectionError

from homeassistant.components.dhcp import async_discovered_service_info
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_ADDRESSES,
    CONF_CREDENTIALS,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_RESPONSE_TIMEOUT,
    DISCOVERED_DEVICES,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import MitsubishiComfortConfigEntry, MitsubishiComfortCoordinator
from .helpers import (
    async_create_missing_address_issue,
    async_reconcile_missing_address_issue,
    build_credentials,
    is_fully_credentialed,
)

_LOGGER = logging.getLogger(__name__)


def _make_device(
    info: DeviceInfo,
    serial: str,
    address: str,
) -> IndoorUnit | KumoStation:
    """Create the appropriate device instance from DeviceInfo."""
    cls = IndoorUnit if info.is_indoor_unit else KumoStation
    # No shared session: the library only closes a connection after each poll
    # or command when it owns the session, freeing one of the adapter's few
    # connection slots.
    return cls(
        name=info.label,
        address=address,
        password_b64=info.password,
        crypto_serial_hex=info.crypto_serial,
        serial=serial,
        connect_timeout=DEFAULT_CONNECT_TIMEOUT,
        response_timeout=DEFAULT_RESPONSE_TIMEOUT,
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: MitsubishiComfortConfigEntry
) -> None:
    """Set up Mitsubishi Comfort from a config entry."""
    # Replay cached per-device credentials so discover_devices() can skip the
    # slow, rate-limited Socket.IO password fetch. The config flow seeds
    # these; without them a second Socket.IO call right after the flow's own
    # is throttled to empty, leaving devices unconfigurable.
    cached_credentials: dict[str, dict[str, str]] = entry.data.get(CONF_CREDENTIALS, {})

    # The issue is not persistent: if the cloud is unreachable below after a
    # restart, addressless devices would retry with no fix flow offered.
    # Reconcile from the stored data now; the fresh device list refines it
    # further down.
    async_reconcile_missing_address_issue(hass, entry)

    # The first setup after the config flow reuses the flow's discovery, so
    # finishing the flow never waits on another Socket.IO password fetch.
    discovered = (
        hass.data.get(DISCOVERED_DEVICES, {}).pop(entry.unique_id, None)
        if entry.unique_id
        else None
    )
    if discovered is not None:
        devices = discovered
    else:
        account = MitsubishiCloudAccount(
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            session=async_get_clientsession(hass),
        )
        try:
            await account.login()
            devices = await account.discover_devices(
                cached_credentials=cached_credentials
            )
        except AuthenticationError as err:
            raise ConfigEntryError("Mitsubishi cloud authentication failed") from err
        except DeviceConnectionError as err:
            raise ConfigEntryNotReady("Cannot reach Mitsubishi cloud") from err

    if not devices:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="no_devices",
        )

    # The cloud provides each device's MAC but never its LAN IP. Register every
    # device with its MAC so the manifest's "registered_devices" DHCP matcher
    # tracks it; DHCP discovery then supplies the IP via async_step_dhcp.
    device_registry = dr.async_get(hass)
    owned_macs = {dr.format_mac(info.mac) for info in devices.values() if info.mac}
    disabled: list[str] = []
    for serial, info in devices.items():
        device_entry = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, serial)},
            # Connections are globally indexed: registering an empty MAC would
            # merge every MAC-less device into one registry entry.
            connections=(
                {(dr.CONNECTION_NETWORK_MAC, info.mac)} if info.mac else set()
            ),
            manufacturer="Mitsubishi",
            name=info.label,
            serial_number=serial,
        )
        # An account can span several sites; the user disables units that are
        # not on this network so they are neither polled nor reported missing.
        if device_entry.disabled:
            disabled.append(serial)

    # Cache the freshly discovered credentials (password, cryptoSerial, MAC) so
    # later setups replay them; also drops entries for devices no longer present.
    credentials = build_credentials(devices)

    # Stored IPs are keyed by MAC; drop any for devices no longer on the account.
    # Addresses come from DHCP discovery (async_step_dhcp), the sighting cache
    # below, and the repair flow — the cloud never returns a device's LAN IP.
    stored: dict[str, str] = entry.data.get(CONF_ADDRESSES, {})
    addresses = {mac: ip for mac, ip in stored.items() if mac in owned_macs}

    # The dhcp component caches every sighting, including devices seen before
    # they were registered here — those never re-fire registered_devices
    # discovery, so look the cache up instead of waiting for a new sighting.
    # Stored addresses win: live discovery handles genuine IP changes.
    discovered = {
        dr.format_mac(info.macaddress): info.ip
        for info in async_discovered_service_info(hass)
    }
    addresses |= {
        mac: ip
        for mac, ip in discovered.items()
        if mac in owned_macs and mac not in addresses
    }

    data_updates: dict[str, Any] = {}
    if credentials != cached_credentials:
        data_updates[CONF_CREDENTIALS] = credentials
    if addresses != stored:
        data_updates[CONF_ADDRESSES] = addresses
    if data_updates:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, **data_updates}
        )

    coordinators: dict[str, MitsubishiComfortCoordinator] = {}
    no_address: list[str] = []
    incomplete: list[str] = []
    for serial, info in devices.items():
        if serial in disabled:
            continue
        if not is_fully_credentialed(info):
            incomplete.append(info.label)
            continue
        address = addresses.get(dr.format_mac(info.mac))
        if not address:
            no_address.append(info.label)
            continue
        _LOGGER.debug("Setting up %s at %s", info.label, address)
        device = _make_device(info, serial, address)
        coordinators[serial] = MitsubishiComfortCoordinator(
            hass, entry, device, info.mac
        )

    if incomplete:
        _LOGGER.debug(
            "The cloud returned incomplete local connection data for %d device(s): %s",
            len(incomplete),
            ", ".join(sorted(incomplete)),
        )
    # A device the cloud cannot locate stays unaddressable across restarts
    # until DHCP discovery reaches it or the user enters an IP in the repair
    # flow; raise a fixable repair issue while any device lacks an address and
    # clear it once they all have one.
    if no_address:
        async_create_missing_address_issue(hass, entry.entry_id)
    else:
        ir.async_delete_issue(hass, DOMAIN, f"missing_address_{entry.entry_id}")
    # The four buckets reconcile: set up + awaiting address + incomplete local
    # data + disabled equals the number of devices on the account.
    _LOGGER.debug(
        "Set up %d of %d device(s); %d awaiting a LAN address, "
        "%d with incomplete local data, %d disabled",
        len(coordinators),
        len(devices),
        len(no_address),
        len(incomplete),
        len(disabled),
    )

    results = await asyncio.gather(
        *(c.async_config_entry_first_refresh() for c in coordinators.values()),
        return_exceptions=True,
    )
    failures: list[ConfigEntryNotReady] = []
    for result in results:
        if isinstance(result, ConfigEntryNotReady):
            failures.append(result)
        elif isinstance(result, BaseException):
            raise result
    if failures and len(failures) == len(results):
        raise failures[0]
    for coordinator, result in zip(coordinators.values(), results, strict=True):
        if isinstance(result, ConfigEntryNotReady):
            _LOGGER.error(
                "Error fetching initial data for %s: %s",
                coordinator.device.name,
                result,
            )

    entry.runtime_data = coordinators

    @callback
    def _async_device_updated(
        event: Event[dr.EventDeviceRegistryUpdatedData],
    ) -> None:
        """Reload when the user disables or enables a device without entities.

        Devices with entities are reloaded by the entity registry's own
        disabled handler; addressless or disabled devices have none, so
        toggling them would otherwise leave the repair issue and setup stale.
        """
        if (
            event.data["action"] != "update"
            or "disabled_by" not in event.data["changes"]
            or (device := device_registry.async_get(event.data["device_id"])) is None
            or device.config_entry_id != entry.entry_id
            # Disabling the config entry also disables its devices; only a
            # user toggling a device should reload.
            or {event.data["changes"]["disabled_by"], device.disabled_by}
            - {None, dr.DeviceEntryDisabler.USER}
        ):
            return
        if er.async_entries_for_device(
            er.async_get(hass), device.id, include_disabled_entities=True
        ):
            return
        hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _async_device_updated)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: MitsubishiComfortConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await asyncio.gather(
        *(c.device.close() for c in entry.runtime_data.values()),
        return_exceptions=True,
    )
