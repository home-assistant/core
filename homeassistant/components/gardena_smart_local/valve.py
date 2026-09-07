"""Valve platform for GARDENA smart local."""

from functools import partial
import logging
from typing import Any, override

from gardena_smart_local_api.devices import Device

from homeassistant.components.valve import ValveEntity, ValveEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DEFAULT_VALVE_DURATION_MINUTES, SUPPORTED_DEVICE_CLASSES
from .coordinator import GardenaSmartLocalConfigEntry, GardenaSmartLocalCoordinator
from .entity import GardenaEntity, find_device_subentry_id

_LOGGER = logging.getLogger(__name__)

# Actions send commands to the gateway's local websocket, cap at 1 so HA
# serializes them instead of firing concurrent commands at the same connection
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GardenaSmartLocalConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up valve entities as devices are discovered."""
    coordinator: GardenaSmartLocalCoordinator = entry.runtime_data
    known_valves: set[tuple[str, int]] = set()

    def _add_new_devices() -> None:
        if not coordinator.data:
            return
        entities_by_subentry_id: dict[str, list] = {}
        for device in coordinator.data.values():
            if not isinstance(device, SUPPORTED_DEVICE_CLASSES):
                continue
            sid = find_device_subentry_id(entry, device.id)
            if sid is None:
                # Valves belong to their device subentry. A device has none
                # while its exclusion is pending, and gets one back if the
                # exclusion fails.
                continue
            for valve_id in device.valve_ids:
                key = (device.id, valve_id)
                if key in known_valves:
                    continue
                known_valves.add(key)
                valve = GardenaValve(coordinator, device, valve_id)
                # A device that leaves the gateway keeps its entity, so the key
                # is only freed once the entity itself is removed, e.g. with
                # its subentry. Including the device again then adds it anew.
                valve.async_on_remove(partial(known_valves.discard, key))
                entities_by_subentry_id.setdefault(sid, []).append(valve)
                _LOGGER.debug(
                    "Adding new valve entity for device %s, valve %s",
                    device.id,
                    valve_id,
                )
        for sid, entities in entities_by_subentry_id.items():
            async_add_entities(entities, config_subentry_id=sid)

    entry.async_on_unload(coordinator.async_add_listener(_add_new_devices))
    _add_new_devices()


class GardenaValve(GardenaEntity, ValveEntity):
    """Representation of a single GARDENA smart valve output."""

    def __init__(
        self,
        coordinator: GardenaSmartLocalCoordinator,
        device: Device,
        valve_id: int = 0,
    ) -> None:
        """Initialize the valve."""
        super().__init__(coordinator, device)
        self._valve_id = valve_id
        # pylint: disable-next=home-assistant-entity-unique-id-redundant-platform
        self._attr_unique_id = f"{device.id}_valve_{valve_id}"
        if len(device.valve_ids) > 1:
            self._attr_translation_key = "valve"
            self._attr_translation_placeholders = {"number": str(valve_id + 1)}
        else:
            self._attr_name = None
        self._attr_reports_position = False
        self._attr_supported_features = (
            ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE
        )

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return True if the valve is closed."""
        device = self.coordinator.data.get(self._device.id)
        if not device:
            return None
        is_opened = device.is_valve_open(self._valve_id)
        return None if is_opened is None else not is_opened

    @override
    async def async_open_valve(self, **kwargs: Any) -> None:
        """Open the valve for the default duration."""
        duration = DEFAULT_VALVE_DURATION_MINUTES * 60
        await self._send_confirmed_command(
            self._device.build_open_valve_obj(self._valve_id, duration)
        )
        _LOGGER.debug(
            "Opening valve %s valve_id=%s duration=%s seconds",
            self._device.id,
            self._valve_id,
            duration,
        )

    @override
    async def async_close_valve(self, **kwargs: Any) -> None:
        """Close the valve."""
        await self._send_confirmed_command(
            self._device.build_close_valve_obj(self._valve_id)
        )
        _LOGGER.debug("Closing valve %s valve_id=%s", self._device.id, self._valve_id)
