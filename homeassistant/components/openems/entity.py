"""Base entity of the channel based OpenEMS platforms."""

from typing import TypedDict, override

from openems_client.openems import OpenEMSDataHandler

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.typing import Undefined


class ChannelDescriptionFields(TypedDict):
    """Entity description fields shared by all channel entities."""

    key: str
    entity_registry_enabled_default: bool
    name: str | Undefined | None
    translation_key: str


def channel_description_fields(channel: OpenEMSDataHandler) -> ChannelDescriptionFields:
    """Return the entity description fields of a channel."""
    return ChannelDescriptionFields(
        key=channel.unique_id,
        entity_registry_enabled_default=channel.primary,
        # primary channels have a translated name, others a generated one
        name=Undefined if channel.primary else channel.display_name,
        translation_key=channel.key,
    )


class OpenEMSChannelEntity[ChannelT: OpenEMSDataHandler](Entity):
    """Entity representing a channel of an OpenEMS component."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        channel: ChannelT,
        entity_description: EntityDescription,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the entity."""
        self._channel: ChannelT = channel
        self.entity_description = entity_description
        self._attr_unique_id = channel.unique_id
        self._attr_device_info = device_info

    @property
    @override
    def available(self) -> bool:
        """Return True while the edge is connected and sends channel data."""
        return super().available and self._channel.available

    @callback
    def _handle_channel_update(self) -> None:
        """Write the state after a value or availability change of the channel."""
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Listen to the channel, which subscribes it at the edge."""
        self.async_on_remove(self._channel.add_listener(self._handle_channel_update))
        await super().async_added_to_hass()
