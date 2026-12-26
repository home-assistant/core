"""Base entity for Duotecno."""

from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate, override

from duotecno.unit import BaseUnit

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN


def display_name(name: str) -> str:
    """Return a Duotecno name as shown in Home Assistant.

    "|" is a line break on Duotecno's OLED buttons ("Breakfast|short"): show it
    as a space, and collapse the extra spaces this can leave.
    """
    return " ".join(name.replace("|", " ").split())


class DuotecnoEntity(Entity):
    """Representation of a Duotecno entity."""

    _attr_should_poll = False

    def __init__(self, unit: BaseUnit, id_prefix: str) -> None:
        """Initialize a Duotecno entity."""
        self._unit = unit
        self._attr_name = display_name(unit.get_name())
        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, f"{id_prefix}-{unit.get_node_address()}"),
            },
            manufacturer="Duotecno",
            name=display_name(unit.get_node_name()),
        )
        self._attr_unique_id = (
            f"{id_prefix}-{unit.get_node_address()}-{unit.get_number()}"
        )

    @override
    async def async_added_to_hass(self) -> None:
        """When added to hass."""
        self._unit.on_status_update(self._on_update)
        self.async_on_remove(lambda: self._unit.remove_status_update(self._on_update))

    async def _on_update(self) -> None:
        """When a unit has an update."""
        self.async_write_ha_state()

    @property
    @override
    def available(self) -> bool:
        """Available state for the unit."""
        return self._unit.is_available()


def api_call[_T: DuotecnoEntity, **_P](
    func: Callable[Concatenate[_T, _P], Awaitable[None]],
) -> Callable[Concatenate[_T, _P], Coroutine[Any, Any, None]]:
    """Catch command exceptions."""

    @wraps(func)
    async def cmd_wrapper(self: _T, *args: _P.args, **kwargs: _P.kwargs) -> None:
        """Wrap all command methods."""
        try:
            await func(self, *args, **kwargs)
        except OSError as exc:
            raise HomeAssistantError(
                f"Error calling {func.__name__} on entity {self.entity_id}"
            ) from exc

    return cmd_wrapper
