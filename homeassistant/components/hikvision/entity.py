"""Base entity for Hikvision integration."""

from typing import override

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import HikvisionConfigEntry
from .const import DOMAIN
from .coordinator import HikvisionImageCoordinator


class HikvisionEntity(Entity):
    """Base class for Hikvision entities."""

    _attr_has_entity_name = True

    # pyhik routes an update to the callbacks registered under this exact
    # identifier and passes it back as the callback message. It also
    # broadcasts to every registered callback when the event stream
    # connects or drops, which is what drives availability.
    _callback_id: str

    # pyhik calls back from its own thread, iterating over a copy of its
    # callbacks, so an update can be queued for the event loop just before the
    # entity is removed and run just after. Checked on the event loop to drop
    # such an update instead of writing the state of a removed entity.
    _stream_updates_wanted = False

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HikvisionConfigEntry,
        channel: int,
    ) -> None:
        """Initialize the entity."""
        super().__init__()
        self._data = entry.runtime_data
        self._camera = self._data.camera
        self._channel = channel

        if self._data.device_type == "NVR":
            # NVR channels get their own device linked to the NVR via via_device_id
            identifier = (DOMAIN, f"{self._data.device_id}_{channel}")
            nvr_id: str | None = dr.async_get_device_id_by_identifier(
                hass, (DOMAIN, self._data.device_id), config_entry_id=entry.entry_id
            )
            if (
                channel_device := dr.async_get(hass).async_get_device_by_identifier(
                    identifier, entry.entry_id
                )
            ) is not None and channel_device.id == nvr_id:
                # A device kept from earlier IDs can be the NVR and the channel at
                # once: it cannot be linked through itself, and it stays the NVR,
                # which the linking of the other channels goes by.
                self._attr_device_info = DeviceInfo(identifiers={identifier})
                return
            self._attr_device_info = DeviceInfo(
                identifiers={identifier},
                via_device_id=nvr_id,
                translation_key="nvr_channel",
                translation_placeholders={
                    "device_name": self._data.device_name,
                    "channel_number": str(channel),
                },
                manufacturer="Hikvision",
                model="NVR channel",
            )
        else:
            # Single camera device
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, self._data.device_id)},
                name=self._data.device_name,
                manufacturer="Hikvision",
                model=self._data.device_type,
            )

    @property
    @override
    def available(self) -> bool:
        """Return true if the device's event stream is connected."""
        return self._camera.stream_connected

    @override
    async def async_added_to_hass(self) -> None:
        """Register callback when entity is added, and drop it on removal."""
        await super().async_added_to_hass()

        self._camera.add_update_callback(self._update_callback, self._callback_id)
        self._stream_updates_wanted = True

        @callback
        def _stop_stream_updates() -> None:
            self._stream_updates_wanted = False
            self._camera.remove_update_callback(
                self._update_callback, self._callback_id
            )

        self.async_on_remove(_stop_stream_updates)

    def _update_callback(self, msg: str) -> None:
        """Handle an update from pyhik's event stream thread."""
        self.hass.loop.call_soon_threadsafe(self._async_handle_stream_update)

    @callback
    def _async_handle_stream_update(self) -> None:
        """Write the state, unless the entity was removed in the meantime."""
        if self._stream_updates_wanted:
            self.async_write_ha_state()


class HikvisionImageEntity(CoordinatorEntity[HikvisionImageCoordinator]):
    """Base class for the image setting entities of a camera."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: HikvisionImageCoordinator,
        entry: HikvisionConfigEntry,
        description: EntityDescription,
        path: str,
    ) -> None:
        """Initialize the entity.

        The path is the camera's own spelling of the setting, used for requests.
        """
        super().__init__(coordinator)
        data = entry.runtime_data
        self.entity_description = description
        self._path = path
        # From the key of the description, not from the path: the firmware can spell
        # or shape a path differently, and the entity must stay the same.
        self._attr_unique_id = f"{data.device_id}_image_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, data.device_id)},
            name=data.device_name,
            manufacturer="Hikvision",
            model=data.device_type,
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the camera reports the setting now.

        Some settings only exist in one mode, like the levels of the advanced noise
        reduction: the camera leaves them out while another mode is used, and
        refuses to write them.
        """
        return super().available and self._reported

    @property
    def _reported(self) -> bool:
        """Return whether the current values of the camera have the setting."""
        return self._path in self.coordinator.data

    @property
    def _value(self) -> str | None:
        """Return the current raw value of the setting."""
        return self.coordinator.data.get(self._path)
