"""Support for loads connected with WMS WebControl pro."""

from typing import Any, override

from wmspro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_responseType,
)

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WebControlProConfigEntry
from .entity import WebControlProGenericEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WebControlProConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the WMS based switches from a config entry."""
    coordinator = config_entry.runtime_data

    async_add_entities(
        WebControlProSwitch(hass, coordinator, dest)
        for dest in coordinator.hub.dests.values()
        if dest.hasAction(ACTION_DESC.LoadSwitch)
    )


class WebControlProSwitch(WebControlProGenericEntity, SwitchEntity):
    """Representation of a WMS based switch."""

    _attr_name = None

    @property
    @override
    def is_on(self) -> bool:
        """Return true if switch is on."""
        action = self._dest.action(ACTION_DESC.LoadSwitch)
        return action["onOffState"]

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        action = self._dest.action(ACTION_DESC.LoadSwitch)
        await action(
            onOffState=True, responseType=WMS_WebControl_pro_API_responseType.Detailed
        )
        self._schedule_refresh(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        action = self._dest.action(ACTION_DESC.LoadSwitch)
        await action(
            onOffState=False, responseType=WMS_WebControl_pro_API_responseType.Detailed
        )
        self._schedule_refresh(False)

    def _schedule_refresh(self, target: bool) -> None:
        """Follow a switch command until its state is reflected."""
        self.coordinator.async_schedule_destination_refresh(
            self._dest, lambda: self.is_on == target, max_reads=2
        )
