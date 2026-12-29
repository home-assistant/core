"""Support for Honeywell Lyric select platform."""

import logging
from typing import override

from aiolyric.objects.device import LyricDevice
from aiolyric.objects.location import LyricLocation
from aiolyric.objects.priority import LyricRoom

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, LYRIC_EXCEPTIONS
from .coordinator import LyricConfigEntry, LyricDataUpdateCoordinator
from .entity import LyricDeviceEntity

_LOGGER = logging.getLogger(__name__)

# Honeywell Lyric API priority types
PRIORITY_TYPE_PICK_A_ROOM = "PickARoom"
PRIORITY_TYPE_FOLLOW_ME = "FollowMe"
PRIORITY_TYPE_WHOLE_HOUSE = "WholeHouse"

# Option shown in the select for the FollowMe mode
OPTION_FOLLOW_ME = "follow_me"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LyricConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Honeywell Lyric select entities based on a config entry."""
    coordinator = entry.runtime_data

    async_add_entities(
        LyricRoomPrioritySelect(coordinator, location, device)
        for location in coordinator.data.locations
        for device in location.devices
        if device.device_class == "Thermostat"
        and device.mac_id is not None
        and coordinator.data.rooms_dict.get(device.mac_id)
    )


class LyricRoomPrioritySelect(LyricDeviceEntity, SelectEntity):
    """Select entity for Honeywell Lyric thermostat room priority."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "room_priority"

    def __init__(
        self,
        coordinator: LyricDataUpdateCoordinator,
        location: LyricLocation,
        device: LyricDevice,
    ) -> None:
        """Initialize the room priority select entity."""
        super().__init__(
            coordinator,
            location,
            device,
            f"{device.mac_id}_room_priority",
        )

    @property
    def _rooms(self) -> dict[int, LyricRoom]:
        """Return the rooms for this thermostat."""
        rooms = self.coordinator.data.rooms_dict.get(self._mac_id, {})
        return {room_id: room for room_id, room in rooms.items() if room_id is not None}

    @property
    @override
    def options(self) -> list[str]:
        """Return the list of available room priority options."""
        room_options = sorted(
            room.room_name for room in self._rooms.values() if room.room_name
        )
        return [OPTION_FOLLOW_ME, *room_options]

    @property
    @override
    def current_option(self) -> str | None:
        """Return the currently selected room priority."""
        priority = self.coordinator.data.priorities_dict.get(self._mac_id)
        if priority is None:
            return None

        current = priority.current_priority
        if current.priority_type == PRIORITY_TYPE_FOLLOW_ME:
            return OPTION_FOLLOW_ME

        if current.priority_type == PRIORITY_TYPE_PICK_A_ROOM:
            selected = current.selected_rooms
            if selected:
                room = self._rooms.get(selected[0])
                if room is not None:
                    return room.room_name

        return None

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the room priority."""
        if option == OPTION_FOLLOW_ME:
            priority_type = PRIORITY_TYPE_FOLLOW_ME
            rooms: list[int] = []
        else:
            priority_type = PRIORITY_TYPE_PICK_A_ROOM
            rooms = [
                next(
                    room_id
                    for room_id, room in self._rooms.items()
                    if room.room_name == option
                )
            ]

        _LOGGER.debug("Set room priority: type=%s, rooms=%s", priority_type, rooms)
        try:
            await self.coordinator.data.update_priority(
                self.location,
                self.device,
                priority_type=priority_type,
                rooms=rooms,
            )
        except LYRIC_EXCEPTIONS as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_to_set_room_priority",
            ) from err
        await self.coordinator.async_refresh()
