"""Support for the Dynalite devices as entities."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, override

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import ChildDeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .bridge import DynaliteBridge, DynaliteConfigEntry
from .const import DOMAIN, LOGGER
from .devices import NETWORK_IDENTIFIER, area_identifier


def async_setup_entry_base(
    hass: HomeAssistant,
    config_entry: DynaliteConfigEntry,
    async_add_entities: AddEntitiesCallback,
    platform: str,
    entity_from_device: Callable,
) -> None:
    """Record the async_add_entities function to add them later."""
    LOGGER.debug("Setting up %s entry = %s", platform, config_entry.data)
    bridge = config_entry.runtime_data

    @callback
    def async_add_entities_platform(devices):
        # assumes it is called with a single platform
        added_entities = [entity_from_device(device, bridge) for device in devices]
        async_add_entities(added_entities)

    bridge.register_add_devices(platform, async_add_entities_platform)


class DynaliteBase(RestoreEntity, ABC):
    """Base class for the Dynalite entities."""

    _attr_has_entity_name = True

    def __init__(self, device: Any, bridge: DynaliteBridge) -> None:
        """Initialize the base class."""
        self._device = device
        self._bridge = bridge
        self._unsub_dispatchers: list[Callable[[], None]] = []
        # None if the entity stands for its whole area, which names it
        self._attr_name = device.item_name
        # The library's ID is only unique within one Dynet network
        key = device.unique_id.removeprefix(f"{DOMAIN}_")
        self._attr_unique_id = f"{bridge.entry_id}_{key}"

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return self._device.available

    @property
    @override
    def device_info(self) -> ChildDeviceInfo:
        """Return the device of the entity's area, a part of the network."""
        area = self._device.parent
        return ChildDeviceInfo(
            identifiers={area_identifier(area.number)},
            name=area.name,
            parent_device_id=dr.async_get_device_id_by_identifier(
                self.hass, NETWORK_IDENTIFIER, config_entry_id=self._bridge.entry_id
            ),
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Handle addition to hass: restore state and register to dispatch."""
        # register for device specific update
        await super().async_added_to_hass()

        cur_state = await self.async_get_last_state()
        if cur_state:
            self.initialize_state(cur_state)
        else:
            LOGGER.warning("Restore state not available for %s", self.entity_id)

        self._unsub_dispatchers.append(
            async_dispatcher_connect(
                self.hass,
                self._bridge.update_signal(self._device),
                self._async_device_updated,
            )
        )
        # register for wide update
        self._unsub_dispatchers.append(
            async_dispatcher_connect(
                self.hass,
                self._bridge.update_signal(),
                self.async_schedule_update_ha_state,
            )
        )

    @callback
    def _async_device_updated(self) -> None:
        """Write the state, and the name if the config has another one."""
        if self._attr_name != self._device.item_name:
            self._attr_name = self._device.item_name
            er.async_get(self.hass).async_update_entity(
                self.entity_id, original_name=self._attr_name
            )
        self.async_schedule_update_ha_state()

    @abstractmethod
    def initialize_state(self, state):
        """Initialize the state from cache."""

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unregister signal dispatch listeners when being removed."""
        for unsub in self._unsub_dispatchers:
            unsub()
        self._unsub_dispatchers = []
