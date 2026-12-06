"""Hub for communication with 1-Wire server or mount_dir."""

import asyncio
import contextlib
from datetime import datetime, timedelta
import logging
import os
from typing import TYPE_CHECKING, TypedDict

from aio_ownet.definitions import OWServerCommonPath
from aio_ownet.exceptions import OWServerError, OWServerReturnError
from aio_ownet.proxy import OWServerStatelessProxy

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util.signal_type import SignalType

from .const import (
    DEVICE_SUPPORT,
    DOMAIN,
    MANUFACTURER_EDS,
    MANUFACTURER_HOBBYBOARDS,
    MANUFACTURER_MAXIM,
    SIMULTANEOUS_TEMPERATURE_FAMILIES,
)
from .model import OWDeviceDescription

if TYPE_CHECKING:
    from .sensor import OneWireSensorEntity

DEVICE_COUPLERS = {
    # Family : [branches]
    "1F": ["aux", "main"]
}

DEVICE_MANUFACTURER = {
    "7E": MANUFACTURER_EDS,
    "EF": MANUFACTURER_HOBBYBOARDS,
}

_DEVICE_SCAN_INTERVAL = timedelta(minutes=5)
_LOGGER = logging.getLogger(__name__)

type OneWireConfigEntry = ConfigEntry[OneWireHub]

SIGNAL_NEW_DEVICE_CONNECTED = SignalType["OneWireHub", list[OWDeviceDescription]](
    f"{DOMAIN}_new_device_connected"
)


def _is_known_device(device_family: str, device_type: str | None) -> bool:
    """Check if device family/type is known to the library."""
    if device_family in ("7E", "EF"):  # EDS or HobbyBoard
        return device_type in DEVICE_SUPPORT[device_family]
    return device_family in DEVICE_SUPPORT


class SimultaneousPollResult(TypedDict):
    """Result of a simultaneous temperature poll."""

    powered: int
    parasitic: int


_DEFAULT_CONVERSION_WAIT_SECONDS = 0.85
_RESOLUTION_WAIT_SECONDS: dict[str, float] = {
    "9": 0.15,
    "10": 0.25,
    "11": 0.45,
    "12": 0.85,
}


class OneWireHub:
    """Hub to communicate with server."""

    owproxy: OWServerStatelessProxy
    devices: list[OWDeviceDescription]
    present_device_ids: set[str]
    _version: str | None = None
    _last_scan_success = True

    def __init__(self, hass: HomeAssistant, config_entry: OneWireConfigEntry) -> None:
        """Initialize."""
        self._hass = hass
        self._config_entry = config_entry
        self._simultaneous_entities: dict[str, OneWireSensorEntity] = {}
        self._device_resolutions: dict[str, str] = {}
        self._simultaneous_lock = asyncio.Lock()

    @callback
    def set_device_resolution(self, device_id: str, resolution: str | None) -> None:
        """Track or clear the known hardware temperature resolution for a device."""
        if resolution in _RESOLUTION_WAIT_SECONDS:
            self._device_resolutions[device_id] = resolution
        else:
            self._device_resolutions.pop(device_id, None)

    @callback
    def register_simultaneous_entity(self, entity: OneWireSensorEntity) -> None:
        """Register a temperature sensor entity eligible for simultaneous polling."""
        if entity.unique_id is not None:
            self._simultaneous_entities[entity.unique_id] = entity

    @callback
    def unregister_simultaneous_entity(self, entity: OneWireSensorEntity) -> None:
        """Unregister a temperature sensor entity."""
        if entity.unique_id is not None:
            self._simultaneous_entities.pop(entity.unique_id, None)

    @property
    def supported_simultaneous_entity_ids(self) -> set[str]:
        """Return active entity IDs eligible for poll_simultaneous."""
        return {
            entity.entity_id
            for entity in self._simultaneous_entities.values()
            if self._is_entity_active(entity)
        }

    def _is_entity_active(self, entity: OneWireSensorEntity) -> bool:
        """Return True if the entity is still registered, loaded, and enabled."""
        return (
            self._config_entry.state is ConfigEntryState.LOADED
            and entity.unique_id is not None
            and entity.unique_id in self._simultaneous_entities
            and entity.enabled
            and entity.hass is not None
        )

    async def async_poll_simultaneous(
        self,
        *,
        conversion_wait: float | None = None,
        include_parasitic: bool = True,
        entity_ids: set[str] | None = None,
    ) -> SimultaneousPollResult:
        """Trigger a simultaneous temperature conversion and update eligible sensors."""
        async with self._simultaneous_lock:
            targets = [
                entity
                for entity in self._simultaneous_entities.values()
                if self._is_entity_active(entity)
                and (entity_ids is None or entity.entity_id in entity_ids)
            ]
            powered_entities = [e for e in targets if e.can_poll_simultaneous]
            parasitic_entities = [e for e in targets if not e.can_poll_simultaneous]

            powered_polled = 0
            powered_failed = 0
            if powered_entities:
                if conversion_wait is not None:
                    wait_s = conversion_wait
                else:
                    wait_s = max(
                        _RESOLUTION_WAIT_SECONDS.get(
                            self._device_resolutions.get(e.device_id, ""),
                            _DEFAULT_CONVERSION_WAIT_SECONDS,
                        )
                        for e in powered_entities
                    )
                try:
                    await self.owproxy.write("/simultaneous/temperature", b"1")
                except OWServerError as exc:
                    for entity in powered_entities:
                        if self._is_entity_active(entity):
                            await entity.async_mark_unavailable(exc)
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="write_failed",
                        translation_placeholders={
                            "device_file": "/simultaneous/temperature"
                        },
                    ) from exc
                await asyncio.sleep(wait_s)
                for entity in powered_entities:
                    if not self._is_entity_active(entity):
                        continue
                    if await entity.async_update_simultaneous():
                        powered_polled += 1
                    else:
                        powered_failed += 1

            parasitic_polled = 0
            parasitic_failed = 0
            if include_parasitic and parasitic_entities:
                for entity in parasitic_entities:
                    if not self._is_entity_active(entity):
                        continue
                    if await entity.async_update_uncached():
                        parasitic_polled += 1
                    else:
                        parasitic_failed += 1

            if powered_failed + parasitic_failed > 0 and (
                powered_polled + parasitic_polled == 0
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="read_failed",
                )

            return {
                "powered": powered_polled,
                "parasitic": parasitic_polled,
            }

    async def _initialize(self) -> None:
        """Connect to the server, and discover connected devices."""
        host = self._config_entry.data[CONF_HOST]
        port = self._config_entry.data[CONF_PORT]
        _LOGGER.debug("Initializing connection to %s:%s", host, port)
        self.owproxy = OWServerStatelessProxy(
            self._config_entry.data[CONF_HOST], self._config_entry.data[CONF_PORT]
        )
        await self.owproxy.validate()
        with contextlib.suppress(OWServerReturnError):
            # Version is not available on all servers
            self._version = (
                await self.owproxy.read(OWServerCommonPath.VERSION)
            ).decode()
        self.devices = await _discover_devices(self.owproxy)
        self.present_device_ids = {device.id for device in self.devices}

    async def initialize(self) -> None:
        """Initialize a config entry."""
        await self._initialize()
        self._populate_device_registry(self.devices)

    @callback
    def _populate_device_registry(self, devices: list[OWDeviceDescription]) -> None:
        """Populate the device registry."""
        device_registry = dr.async_get(self._hass)
        for device in devices:
            device.device_info.sw_version = self._version
            if device.parent_id is not None:
                # Devices are ordered parents-first, so a device's parent is
                # already registered by the time we reach the device.
                device.device_info.via_device_id = dr.async_get_device_id_by_identifier(
                    self._hass,
                    (DOMAIN, device.parent_id),
                    config_entry_id=self._config_entry.entry_id,
                )
            device_registry.async_get_or_create_from_info(
                config_entry_id=self._config_entry.entry_id,
                device_info=device.device_info,
            )

    @callback
    def forget_device(self, device_id: str) -> None:
        """Forget a removed device, so that it is added again if reconnected."""
        self.devices = [device for device in self.devices if device.id != device_id]
        self._device_resolutions.pop(device_id, None)

    def schedule_scan_for_new_devices(self) -> None:
        """Schedule a regular scan of the bus for new devices."""
        self._config_entry.async_on_unload(
            async_track_time_interval(
                self._hass, self._scan_for_new_devices, _DEVICE_SCAN_INTERVAL
            )
        )

    async def _scan_for_new_devices(self, _: datetime) -> None:
        """Scan the bus for new devices."""
        try:
            devices = await _discover_devices(self.owproxy)
        except OWServerError as exc:
            if self._last_scan_success:
                _LOGGER.info("Error scanning for new devices: %s", exc)
                self._last_scan_success = False
            return
        if not self._last_scan_success:
            self._last_scan_success = True
            _LOGGER.info("Scanning for new devices recovered")
        self.present_device_ids = {device.id for device in devices}
        scanned_by_id = {device.id: device for device in devices}
        for known_device in self.devices:
            if (scanned := scanned_by_id.get(known_device.id)) is None:
                continue
            if scanned.powered != known_device.powered:
                known_device.powered = scanned.powered
                new_can_poll = bool(scanned.powered)
                for entity in self._simultaneous_entities.values():
                    if entity.device_id == known_device.id:
                        entity.update_powered(new_can_poll)
        existing_device_ids = [device.id for device in self.devices]
        new_devices = [
            device for device in devices if device.id not in existing_device_ids
        ]
        if new_devices:
            self.devices.extend(new_devices)
            # Include known devices, to restore links to a re-added parent
            self._populate_device_registry(devices)
            async_dispatcher_send(
                self._hass, SIGNAL_NEW_DEVICE_CONNECTED, self, new_devices
            )


async def _discover_devices(
    owproxy: OWServerStatelessProxy, path: str = "/", parent_id: str | None = None
) -> list[OWDeviceDescription]:
    """Discover all server devices."""
    devices: list[OWDeviceDescription] = []
    for device_path in await owproxy.dir(path):
        device_id = os.path.split(os.path.split(device_path)[0])[1]
        device_family = (await owproxy.read(f"{device_path}family")).decode()
        _LOGGER.debug("read `%sfamily`: %s", device_path, device_family)
        device_type = await _get_device_type(owproxy, device_path)
        if not _is_known_device(device_family, device_type):
            _LOGGER.warning(
                "Ignoring unknown device family/type (%s/%s) found for device %s",
                device_family,
                device_type,
                device_id,
            )
            continue
        device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer=DEVICE_MANUFACTURER.get(device_family, MANUFACTURER_MAXIM),
            model=None,  # cleanup from #135279
            model_id=device_type,
            name=device_id,
            serial_number=device_id[3:],
        )
        powered: bool | None = None
        if device_family in SIMULTANEOUS_TEMPERATURE_FAMILIES:
            try:
                powered = (await owproxy.read(f"{device_path}power")).decode(
                    "ascii"
                ).strip() == "1"
            except OWServerError as err:
                _LOGGER.debug(
                    "Unable to read power state for %s, treating as parasitic until resolved: %s",
                    device_id,
                    err,
                )
                powered = None
        device = OWDeviceDescription(
            device_info=device_info,
            id=device_id,
            family=device_family,
            path=device_path,
            type=device_type,
            parent_id=parent_id,
            powered=powered,
        )
        devices.append(device)
        if device_branches := DEVICE_COUPLERS.get(device_family):
            for branch in device_branches:
                devices += await _discover_devices(
                    owproxy, f"{device_path}{branch}", device_id
                )

    return devices


async def _get_device_type(
    owproxy: OWServerStatelessProxy, device_path: str
) -> str | None:
    """Get device model."""
    try:
        device_type = (await owproxy.read(f"{device_path}type")).decode()
    except OWServerReturnError as exc:
        _LOGGER.debug("Unable to read `%stype`: %s", device_path, exc)
        return None
    _LOGGER.debug("read `%stype`: %s", device_path, device_type)
    if device_type == "EDS":
        device_type = (await owproxy.read(f"{device_path}device_type")).decode()
        _LOGGER.debug("read `%sdevice_type`: %s", device_path, device_type)
    return device_type
