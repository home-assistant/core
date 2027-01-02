"""The Control4 integration."""

from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate, override

from aiohttp import ClientError
from pyControl4.error_handling import C4CorruptResponse, C4Exception

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import Control4RuntimeData
from .const import DOMAIN
from .coordinator import Control4DataUpdateCoordinator


def control4_command[_EntityT: Control4Entity, **_P](
    func: Callable[Concatenate[_EntityT, _P], Coroutine[Any, Any, None]],
) -> Callable[Concatenate[_EntityT, _P], Coroutine[Any, Any, None]]:
    """Raise HomeAssistantError when a Control4 command fails."""

    @wraps(func)
    async def wrapper(self: _EntityT, *args: _P.args, **kwargs: _P.kwargs) -> None:
        try:
            await func(self, *args, **kwargs)
        except (TimeoutError, ClientError, C4CorruptResponse) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
        except C4Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_not_accepted",
                translation_placeholders={"entity_id": self.entity_id},
            ) from err

    return wrapper


class Control4Entity(CoordinatorEntity[Control4DataUpdateCoordinator]):
    """Base entity for Control4."""

    def __init__(
        self,
        runtime_data: Control4RuntimeData,
        coordinator: Control4DataUpdateCoordinator,
        name: str | None,
        idx: int,
        device_name: str | None,
        device_manufacturer: str | None,
        device_model: str | None,
        device_id: int,
    ) -> None:
        """Initialize a Control4 entity."""
        super().__init__(coordinator)
        self.runtime_data = runtime_data
        self._attr_name = name
        self._attr_unique_id = f"{runtime_data.controller_unique_id}_{idx}"
        self._idx = idx
        self._controller_unique_id = runtime_data.controller_unique_id
        self._device_name = device_name
        self._device_manufacturer = device_manufacturer
        self._device_model = device_model
        self._device_id = device_id

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return info of parent Control4 device of entity."""
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._device_id))},
            manufacturer=self._device_manufacturer,
            model=self._device_model,
            name=self._device_name,
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, self._controller_unique_id),
                config_entry_id=self.coordinator.config_entry.entry_id,
            ),
        )
