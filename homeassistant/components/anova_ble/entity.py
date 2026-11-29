"""Base entity for the Anova BLE integration."""

from collections.abc import Awaitable

from pyanova_ble import AnovaBLEError, AnovaBLENotRunningError, AnovaBLERejectedError

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AnovaBLECoordinator


class AnovaBLEEntity(CoordinatorEntity[AnovaBLECoordinator]):
    """An entity of the cooker."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AnovaBLECoordinator, key: str | None) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        address = dr.format_mac(coordinator.client.address)
        self._attr_unique_id = address if key is None else f"{address}_{key}"
        self._attr_device_info = DeviceInfo(
            connections={(dr.CONNECTION_BLUETOOTH, address)},
            manufacturer="Anova",
            model="Precision Cooker",
            name=coordinator.config_entry.title,
            serial_number=coordinator.device_details.serial_number,
            sw_version=coordinator.device_details.firmware_version,
        )

    async def _async_command(self, command: Awaitable[None]) -> None:
        try:
            await self.coordinator.async_execute(command)
        except AnovaBLERejectedError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_rejected",
            ) from err
        except AnovaBLENotRunningError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_cooking",
            ) from err
        except AnovaBLEError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
