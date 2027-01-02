"""Common entity for VeSync Component."""

import asyncio
from collections.abc import Awaitable
from typing import Any, override

from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import ConnectionStatus
from pyvesync.utils.errors import VeSyncError

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .common import device_id
from .const import DOMAIN
from .coordinator import VeSyncDataCoordinator


class VeSyncBaseEntity[T: VeSyncBaseDevice[Any]](
    CoordinatorEntity[VeSyncDataCoordinator]
):
    """Base class for VeSync Entity Representations."""

    _attr_has_entity_name = True

    def __init__(self, device: T, coordinator: VeSyncDataCoordinator) -> None:
        """Initialize the VeSync device."""
        super().__init__(coordinator)
        self.device = device
        self._attr_unique_id = self.base_unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self.base_unique_id)},
            name=self.device.device_name,
            model=self.device.device_type,
            manufacturer="VeSync",
            sw_version=self.device.current_firm_version,
        )

    @property
    def base_unique_id(self) -> str:
        """Return the ID of this device."""
        # The unique_id property may be overridden in subclasses, such as in
        # sensors. Maintaining base_unique_id allows us to group related
        # entities under a single device.
        return device_id(self.device)

    @property
    @override
    def available(self) -> bool:
        """Return True if device is available."""
        return (
            super().available
            and self.device.state.connection_status == ConnectionStatus.ONLINE
        )

    async def _async_send_command(
        self, command: Awaitable[bool], *, hold: bool = True
    ) -> None:
        """Await a device command and raise if it fails."""
        try:
            # A poll running at the same time could overwrite the new state
            async with self.coordinator.device_lock(self.device):
                # Drop the previous call's response so a stale message is never shown
                self.device.last_response = None
                try:
                    success = await command
                except VeSyncError as err:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="api_response_error"
                    ) from err
                if success:
                    if hold:
                        self.coordinator.async_mark_command(self.device)
                    return
                response = self.device.last_response
        finally:
            # Avoids a never awaited warning if cancelled while waiting for the lock
            if asyncio.iscoroutine(command):
                command.close()
        # The VeSync message is untranslated, but often explains the failure
        if response is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"message": response.message},
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="command_failed_no_response"
        )
