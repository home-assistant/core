"""Base entity for the Electra Smart integration."""

from typing import override

from electrasmart.api import STATUS_SUCCESS, Attributes, ElectraApiError
from electrasmart.device import ElectraAirConditioner

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, UNAVAILABLE_THRESH_SEC
from .coordinator import ElectraSmartCoordinator


class ElectraEntity(CoordinatorEntity[ElectraSmartCoordinator]):
    """Define a base Electra AC entity."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: ElectraSmartCoordinator, device: ElectraAirConditioner
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._device = device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.mac)},
            connections={(CONNECTION_NETWORK_MAC, device.mac)},
            name=device.name,
            model=device.model or None,
            manufacturer=device.manufactor or None,
            serial_number=device.serial_number or None,
            sw_version=device.fm_version or None,
            hw_version=device.hw_version or None,
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if the AC is available.

        The coordinator reports a failed poll as a successful refresh, so its
        availability says nothing about a single AC. Report an AC that has
        stopped sending telemetry as unavailable instead of serving the state
        it last reported.
        """
        return (
            not self._device.is_disconnected(UNAVAILABLE_THRESH_SEC)
            and super().available
        )

    async def async_send_operation_state(self) -> None:
        """Send the operation state a command just set.

        The API keeps serving the previous state for a few seconds after a
        write, so the polls of this device are skipped until it catches up.

        The caller holds the command lock of the AC, so the change it made and
        the rollback of a write the cloud refuses stay in the same critical
        section as this write.
        """
        try:
            resp = await self.coordinator.api.set_state(self._device)
        except ElectraApiError as exp:
            raise HomeAssistantError(
                f"Error communicating with Electra API: {exp}"
            ) from exp

        if not (
            resp[Attributes.STATUS] == STATUS_SUCCESS
            and resp[Attributes.DATA][Attributes.RES] == STATUS_SUCCESS
        ):
            self._async_write_ha_state()
            raise HomeAssistantError(
                f"Failed to update {self.entity_id}, error: {resp}"
            )

        self.coordinator.async_command_sent(self._device.mac)
