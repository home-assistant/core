"""Base entity for Intesis Modbus gateways and the air conditioner behind them."""

from collections.abc import Awaitable, Callable
from typing import override

from intesis_gw_modbus import UnsupportedValueError
from modbus_connection import ModbusError

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IntesisCoordinator, IntesisUnitCoordinator


class IntesisEntity(CoordinatorEntity[IntesisCoordinator | IntesisUnitCoordinator]):
    """Defines a base Intesis entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: IntesisCoordinator | IntesisUnitCoordinator,
        key: str,
        report_name: str | None,
    ) -> None:
        """Place the entity on the device its coordinator follows.

        That is the gateway, or the air conditioner behind it. report_name is
        the gateway sub-system the entity's value is read from; an entity that
        reads no value, such as a button, has none.
        """
        super().__init__(coordinator)
        self._report_name = report_name
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        self._attr_device_info = coordinator.device_info

    @property
    @override
    def available(self) -> bool:
        """Whether this entity's value was read in the most recent poll."""
        return super().available and (
            self._report_name is None
            or self._report_name in self.coordinator.data.updated
        )

    async def _async_write(self, write: Callable[[], Awaitable[None]]) -> None:
        """Run one write against the gateway, then read back what it took.

        The gateway is polled at once, also after a write that failed: a
        debounced refresh would leave the state from before the write in place
        until the next poll, and a failed write may have been applied in part.
        """
        try:
            await write()
        except UnsupportedValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unsupported_value",
            ) from err
        except ModbusError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
            ) from err
        finally:
            await self.coordinator.config_entry.runtime_data.gateway.async_refresh()
