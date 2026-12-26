"""Support for AlarmDecoder-based alarm control panels entity."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from . import AlarmDecoderConfigEntry
from .const import DOMAIN


class AlarmDecoderEntity(Entity):
    """Define a base AlarmDecoder entity."""

    _attr_has_entity_name = True

    def __init__(self, entry: AlarmDecoderConfigEntry, client) -> None:
        """Initialize the alarm decoder entity."""
        self._client = client
        self._entry_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, client.serial_number)},
            manufacturer="NuTech",
            serial_number=client.serial_number,
            sw_version=client.version_number,
        )
