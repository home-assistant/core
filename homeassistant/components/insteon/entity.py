"""Insteon base entity."""

import asyncio
from collections import defaultdict
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
import functools
import logging
from typing import Any, override

from pyinsteon import devices
from pyinsteon.constants import ResponseStatus

from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity import Entity
from homeassistant.util.hass_dict import HassKey

from .const import (
    DOMAIN,
    SIGNAL_ADD_DEFAULT_LINKS,
    SIGNAL_LOAD_ALDB,
    SIGNAL_PRINT_ALDB,
    SIGNAL_REMOVE_ENTITY,
    SIGNAL_SAVE_DEVICES,
    STATE_NAME_LABEL_MAP,
)
from .utils import device_serial_number, find_property, print_aldb_to_log

_LOGGER = logging.getLogger(__name__)

DATA_PROPERTY_LOCKS: HassKey[defaultdict[str, asyncio.Lock]] = HassKey(
    f"{DOMAIN}_property_locks"
)


class InsteonEntity(Entity):
    """INSTEON abstract base entity."""

    _attr_should_poll = False

    def __init__(self, device, group):
        """Initialize the INSTEON binary sensor."""
        self._insteon_device_group = device.groups[group]
        self._insteon_device = device
        self._unsub_entity_id_signals: list[Callable[[], None]] = []

    @override
    def __hash__(self):
        """Return the hash of the Insteon Entity."""
        return hash(self._insteon_device)

    @property
    def address(self):
        """Return the address of the node."""
        return str(self._insteon_device.address)

    @property
    def insteon_group(self):
        """Return the INSTEON group that the entity responds to."""
        return self._insteon_device_group.group

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID."""
        if self._insteon_device_group.group == 0x01:
            uid = self._insteon_device.id
        else:
            uid = f"{self._insteon_device.id}_{self._insteon_device_group.group}"
        return uid

    @property
    @override
    def name(self):
        """Return the name of the node (used for Entity_ID)."""
        # Set a base description
        if (description := self._insteon_device.description) is None:
            description = "Unknown Device"
        # Get an extension label if there is one
        if extension := self._get_label():
            extension = f" {extension}"
        return f"{description} {self._insteon_device.address}{extension}"

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Provide attributes for display on device card."""
        return {
            "insteon_address": self.address,
            "insteon_group": self.insteon_group,
        }

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        config_entry = self.platform.config_entry
        assert config_entry
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._insteon_device.address))},
            manufacturer="SmartLabs, Inc",
            model=(
                f"{self._insteon_device.model} ({self._insteon_device.cat!r},"
                f" 0x{self._insteon_device.subcat:02x})"
            ),
            name=f"{self._insteon_device.description} {self._insteon_device.address}",
            serial_number=device_serial_number(self._insteon_device),
            sw_version=(
                f"{self._insteon_device.firmware:02x} Engine Version:"
                f" {self._insteon_device.engine_version}"
            ),
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, str(devices.modem.address)),
                config_entry_id=config_entry.entry_id,
            ),
            configuration_url=f"homeassistant://insteon/device/config/{self._insteon_device.id}",
        )

    @callback
    def async_entity_update(self, name, address, value, group):
        """Receive notification from transport that new data exists."""
        _LOGGER.debug(
            "Received update for device %s group %d value %s",
            address,
            group,
            value,
        )
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register INSTEON update events."""
        _LOGGER.debug(
            "Tracking updates for device %s group %d name %s",
            self.address,
            self.insteon_group,
            self._insteon_device_group.name,
        )
        self._insteon_device_group.subscribe(self.async_entity_update)
        self._async_connect_entity_id_signals()
        self.async_on_remove(self._async_disconnect_entity_id_signals)
        remove_signal = f"{self._insteon_device.address.id}_{SIGNAL_REMOVE_ENTITY}"
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                remove_signal,
                functools.partial(self.async_remove, force_remove=True),
            )
        )

    @callback
    def _async_connect_entity_id_signals(self) -> None:
        """Connect the service signals, which are keyed on the entity_id."""
        self._unsub_entity_id_signals = [
            async_dispatcher_connect(
                self.hass, f"{self.entity_id}_{SIGNAL_LOAD_ALDB}", self._async_read_aldb
            ),
            async_dispatcher_connect(
                self.hass, f"{self.entity_id}_{SIGNAL_PRINT_ALDB}", self._print_aldb
            ),
            async_dispatcher_connect(
                self.hass,
                f"{self.entity_id}_{SIGNAL_ADD_DEFAULT_LINKS}",
                self._async_add_default_links,
            ),
        ]

    @callback
    def _async_disconnect_entity_id_signals(self) -> None:
        """Disconnect the service signals."""
        for unsub in self._unsub_entity_id_signals:
            unsub()
        self._unsub_entity_id_signals = []

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Reconnect the service signals for the new entity_id."""
        super().async_entity_id_changed(old_entity_id)
        self._async_disconnect_entity_id_signals()
        self._async_connect_entity_id_signals()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe to INSTEON update events."""
        _LOGGER.debug(
            "Remove tracking updates for device %s group %d name %s",
            self.address,
            self.insteon_group,
            self._insteon_device_group.name,
        )
        self._insteon_device_group.unsubscribe(self.async_entity_update)

    async def _async_read_aldb(self, reload):
        """Call device load process and print to log."""
        await self._insteon_device.aldb.async_load(refresh=reload)
        self._print_aldb()
        async_dispatcher_send(self.hass, SIGNAL_SAVE_DEVICES)

    def _print_aldb(self):
        """Print the device ALDB to the log file."""
        print_aldb_to_log(self._insteon_device.aldb)

    def get_device_property(self, name: str):
        """Get a single Insteon device property value (raw)."""
        if (prop := self._insteon_device.properties.get(name)) is not None:
            return prop.value
        return None

    def _get_label(self):
        """Get the device label for grouped devices."""
        label = ""
        if len(self._insteon_device.groups) > 1:
            if self._insteon_device_group.name in STATE_NAME_LABEL_MAP:
                label = STATE_NAME_LABEL_MAP[self._insteon_device_group.name]
            else:
                label = f"Group {self.insteon_group:d}"
        return label

    async def _async_add_default_links(self):
        """Add default links between the device and the modem."""
        await self._insteon_device.async_add_default_links()

    def _check_command_result(self, result: ResponseStatus) -> None:
        """Raise HomeAssistantError if an Insteon command did not succeed."""
        if result in (ResponseStatus.SUCCESS, ResponseStatus.RUN_ON_WAKE):
            return
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={
                "address": self.address,
                "status": str(result),
            },
        )


class InsteonPropertyEntity(Entity):
    """Base entity for a configuration property of an Insteon device.

    The Insteon panel reads and writes the operating flags and extended
    properties of a device. Entities derived from this class expose one of them,
    and write it with the same pyinsteon calls the panel uses.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    property_name: str
    property_group: int

    def __init__(self, device) -> None:
        """Initialize the entity for the property of the device."""
        self._insteon_device = device
        self._prop = find_property(device, self.property_name)
        self._attr_unique_id = f"{device.id}_{self.property_name}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(device.address))},
            name=f"{device.description} {device.address}",
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Provide attributes for display on device card."""
        return {
            "insteon_address": str(self._insteon_device.address),
            "insteon_property": self.property_name,
        }

    @override
    async def async_added_to_hass(self) -> None:
        """Register for updates of the property and removal of the device."""
        self._prop.subscribe(self._async_property_updated)
        self.async_on_remove(
            functools.partial(self._prop.unsubscribe, self._async_property_updated)
        )
        remove_signal = f"{self._insteon_device.address.id}_{SIGNAL_REMOVE_ENTITY}"
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                remove_signal,
                functools.partial(self.async_remove, force_remove=True),
            )
        )

    @callback
    def _async_property_updated(self, name, value) -> None:
        """Receive the value of the property after a read or a write."""
        self.async_write_ha_state()

    @asynccontextmanager
    async def _async_only_this_property(self) -> AsyncGenerator[None]:
        """Reserve the device for a read or a write of the property.

        Reads and writes of a device run one after the other. pyinsteon writes
        every changed property of a device at once, and a read drops the
        changes. Changes of other properties, made in the Insteon panel and not
        written yet, are set aside so that they are neither written nor lost.
        """
        device = self._insteon_device
        locks = self.hass.data.setdefault(
            DATA_PROPERTY_LOCKS, defaultdict(asyncio.Lock)
        )
        async with locks[device.address.id]:
            pending = [
                (prop, prop.new_value)
                for prop in (
                    *device.operating_flags.values(),
                    *device.properties.values(),
                )
                if prop.is_dirty
            ]
            for prop, _ in pending:
                prop.new_value = None
            try:
                yield
            finally:
                for prop, new_value in pending:
                    if not prop.is_dirty:
                        prop.new_value = new_value

    def _raise_for_result(self, result: ResponseStatus, translation_key: str) -> None:
        """Raise an error if the device did not carry out a read or a write."""
        if result in (ResponseStatus.SUCCESS, ResponseStatus.RUN_ON_WAKE):
            return
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders={
                "property": self.property_name,
                "address": str(self._insteon_device.address),
                "result": str(result),
            },
        )

    async def _async_read(self) -> None:
        """Read the operating flags that hold the property from the device."""
        device = self._insteon_device
        if device.is_battery:
            # A battery device reads all of its operating flags when it wakes up.
            result = await device.async_read_op_flags()
        else:
            result = await device.async_read_op_flags(group=self.property_group)
        self._raise_for_result(result, "read_failed")

    async def async_update(self) -> None:
        """Read the property from the device."""
        async with self._async_only_this_property():
            await self._async_read()
        async_dispatcher_send(self.hass, SIGNAL_SAVE_DEVICES)

    async def _async_write(self, value: bool | float) -> None:
        """Write the value of the property to the device."""
        async with self._async_only_this_property():
            self._prop.new_value = value
            if not self._prop.is_dirty:
                # The device may not have the value that Home Assistant knows,
                # for example when its reply to an earlier write was lost.
                await self._async_read()
                self._prop.new_value = value
            if self._prop.is_dirty:
                result = await self._insteon_device.async_write_config()
                if result not in (ResponseStatus.SUCCESS, ResponseStatus.RUN_ON_WAKE):
                    self._prop.new_value = None
                self._raise_for_result(result, "write_failed")
        async_dispatcher_send(self.hass, SIGNAL_SAVE_DEVICES)
