"""Support for the Fibaro devices."""

from collections.abc import Mapping
import logging
from typing import Any, override

from pyfibaro.fibaro_device import DeviceModel

from homeassistant.const import ATTR_ARMED, ATTR_BATTERY_LEVEL
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify

from . import FibaroController

_LOGGER = logging.getLogger(__name__)


class FibaroEntity(Entity):
    """Representation of a Fibaro device entity."""

    _attr_should_poll = False

    def __init__(
        self,
        fibaro_device: DeviceModel,
        controller: FibaroController,
        use_child_device_info: bool = False,
    ) -> None:
        """Initialize the device."""
        self.fibaro_device = fibaro_device
        self.controller = controller

        room_name = controller.get_room_name(fibaro_device.room_id)

        self._attr_name = f"{room_name} {fibaro_device.name}"
        self._attr_unique_id = (
            f"{slugify(controller.hub_serial)}.{fibaro_device.fibaro_id}"
        )

        if use_child_device_info:
            self._attr_device_info = self.controller.get_child_device_info(
                fibaro_device
            )
        else:
            self._attr_device_info = self.controller.get_device_info(fibaro_device)
        # propagate hidden attribute set in fibaro home center to HA
        if not fibaro_device.visible:
            self._attr_entity_registry_visible_default = False

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added to hass."""
        self.async_on_remove(
            self.controller.register(
                self.fibaro_device.fibaro_id, self._update_callback
            )
        )

        # Calculate initial state
        self._async_update_data()

    def _update_callback(self, fibaro_device: DeviceModel) -> None:
        """Update and write the state by delegating to the event loop."""

        @callback
        def update_and_write() -> None:
            self._async_update_data()
            self.async_write_ha_state()

        self.hass.loop.call_soon_threadsafe(update_and_write)

    @property
    def level(self) -> int | None:
        """Get the level of Fibaro device."""
        if self.fibaro_device.value.has_value:
            return self.fibaro_device.value.int_value()
        return None

    @property
    def level2(self) -> int | None:
        """Get the tilt level of Fibaro device."""
        if self.fibaro_device.value_2.has_value:
            return self.fibaro_device.value_2.int_value()
        return None

    def set_level(self, level: int) -> None:
        """Set the level of Fibaro device."""
        self.action("setValue", [level])
        if self.fibaro_device.value.has_value:
            self.fibaro_device.properties["value"] = level
        if self.fibaro_device.has_brightness:
            self.fibaro_device.properties["brightness"] = level

    def set_level2(self, level: int) -> None:
        """Set the level2 of Fibaro device."""
        self.action("setValue2", [level])
        if self.fibaro_device.value_2.has_value:
            self.fibaro_device.properties["value2"] = level

    def call_turn_on(self) -> None:
        """Turn on the Fibaro device."""
        self.action("turnOn")

    def call_turn_off(self) -> None:
        """Turn off the Fibaro device."""
        self.action("turnOff")

    def call_set_color(self, red: int, green: int, blue: int, white: int) -> None:
        """Set the color of Fibaro device."""
        red = int(max(0, min(255, red)))
        green = int(max(0, min(255, green)))
        blue = int(max(0, min(255, blue)))
        white = int(max(0, min(255, white)))
        color_str = f"{red},{green},{blue},{white}"
        self.fibaro_device.properties["color"] = color_str
        self.action("setColor", [str(red), str(green), str(blue), str(white)])

    def action(self, cmd: str, args: list[Any] | None = None) -> None:
        """Perform an action on the Fibaro HC."""
        self.fibaro_device.execute_action(cmd, args)

    @property
    def current_binary_state(self) -> bool:
        """Return the current binary state."""
        return self.fibaro_device.value.bool_value(False)

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the state attributes of the device."""
        attr = {"fibaro_id": self.fibaro_device.fibaro_id}

        if self.fibaro_device.has_battery_level:
            attr[ATTR_BATTERY_LEVEL] = self.fibaro_device.battery_level
        if self.fibaro_device.has_armed:
            attr[ATTR_ARMED] = self.fibaro_device.armed

        return attr

    def _async_update_data(self) -> None:
        """Update the available state of the entity."""
        if self.fibaro_device.has_dead:
            self._attr_available = not self.fibaro_device.dead
