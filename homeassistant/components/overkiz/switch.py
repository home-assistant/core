"""Support for Overkiz switches."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState
from pyoverkiz.enums.ui import UIClass, UIWidget
from pyoverkiz.types import StateType as OverkizStateType

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OverkizDataConfigEntry
from .const import IGNORED_OVERKIZ_DEVICES
from .entity import OverkizExecutableEntity


@dataclass(frozen=True, kw_only=True)
class OverkizSwitchDescription(SwitchEntityDescription):
    """Class to describe an Overkiz switch."""

    turn_on: str
    turn_off: str
    is_on: Callable[[Callable[[str], OverkizStateType]], bool] | None = None
    turn_on_args: OverkizStateType | list[OverkizStateType] | None = None
    turn_off_args: OverkizStateType | list[OverkizStateType] | None = None
    # Limit a description that is looked up by state to devices with this widget
    widget: UIWidget | None = None


SWITCH_DESCRIPTIONS: list[OverkizSwitchDescription] = [
    OverkizSwitchDescription(
        key=UIWidget.DOMESTIC_HOT_WATER_TANK,
        turn_on=OverkizCommand.SET_FORCE_HEATING,
        turn_on_args=OverkizCommandParam.ON,
        turn_off=OverkizCommand.SET_FORCE_HEATING,
        turn_off_args=OverkizCommandParam.OFF,
        is_on=lambda select_state: (
            select_state(OverkizState.IO_FORCE_HEATING) == OverkizCommandParam.ON
        ),
        icon="mdi:water-boiler",
    ),
    OverkizSwitchDescription(
        key=UIClass.ON_OFF,
        turn_on=OverkizCommand.ON,
        turn_off=OverkizCommand.OFF,
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_ON_OFF) == OverkizCommandParam.ON
        ),
        device_class=SwitchDeviceClass.OUTLET,
    ),
    OverkizSwitchDescription(
        key=UIClass.SWIMMING_POOL,
        turn_on=OverkizCommand.ON,
        turn_off=OverkizCommand.OFF,
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_ON_OFF) == OverkizCommandParam.ON
        ),
        icon="mdi:pool",
    ),
    OverkizSwitchDescription(
        key=UIWidget.RTD_INDOOR_SIREN,
        turn_on=OverkizCommand.ON,
        turn_off=OverkizCommand.OFF,
        icon="mdi:bell",
    ),
    OverkizSwitchDescription(
        key=UIWidget.RTD_OUTDOOR_SIREN,
        turn_on=OverkizCommand.ON,
        turn_off=OverkizCommand.OFF,
        icon="mdi:bell",
    ),
    OverkizSwitchDescription(
        key=UIWidget.STATELESS_ALARM_CONTROLLER,
        turn_on=OverkizCommand.ALARM_ON,
        turn_off=OverkizCommand.ALARM_OFF,
        icon="mdi:shield-lock",
    ),
    OverkizSwitchDescription(
        key=UIWidget.STATELESS_EXTERIOR_HEATING,
        turn_on=OverkizCommand.ON,
        turn_off=OverkizCommand.OFF,
        icon="mdi:radiator",
    ),
    OverkizSwitchDescription(
        key=UIWidget.MY_FOX_SECURITY_CAMERA,
        name="Camera shutter",
        turn_on=OverkizCommand.OPEN,
        turn_off=OverkizCommand.CLOSE,
        icon="mdi:camera-lock",
        is_on=lambda select_state: (
            select_state(OverkizState.MYFOX_SHUTTER_STATUS)
            == OverkizCommandParam.OPENED
        ),
        entity_category=EntityCategory.CONFIG,
    ),
    OverkizSwitchDescription(
        key=UIWidget.DISCRETE_EXTERIOR_HEATING,
        turn_on=OverkizCommand.ON,
        turn_off=OverkizCommand.OFF,
        icon="mdi:radiator",
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_ON_OFF) == OverkizCommandParam.ON
        ),
    ),
    # Oven/DynamicOven
    OverkizSwitchDescription(
        key=UIClass.OVEN,
        turn_on=OverkizCommand.START,
        turn_off=OverkizCommand.STOP,
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_STARTED_STOPPED)
            == OverkizCommandParam.STARTED
        ),
    ),
]

SUPPORTED_DEVICES = {
    description.key: description for description in SWITCH_DESCRIPTIONS
}

STATE_SWITCH_DESCRIPTIONS: list[OverkizSwitchDescription] = [
    # AtlanticPassAPCHeatingAndCoolingZone
    OverkizSwitchDescription(
        key=OverkizState.CORE_HEATING_ON_OFF,
        name="Heating",
        turn_on=OverkizCommand.SET_HEATING_ON_OFF,
        turn_on_args=OverkizCommandParam.ON,
        turn_off=OverkizCommand.SET_HEATING_ON_OFF,
        turn_off_args=OverkizCommandParam.OFF,
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_HEATING_ON_OFF) == OverkizCommandParam.ON
        ),
        entity_category=EntityCategory.CONFIG,
    ),
    OverkizSwitchDescription(
        key=OverkizState.CORE_COOLING_ON_OFF,
        name="Cooling",
        turn_on=OverkizCommand.SET_COOLING_ON_OFF,
        turn_on_args=OverkizCommandParam.ON,
        turn_off=OverkizCommand.SET_COOLING_ON_OFF,
        turn_off_args=OverkizCommandParam.OFF,
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_COOLING_ON_OFF) == OverkizCommandParam.ON
        ),
        entity_category=EntityCategory.CONFIG,
    ),
    OverkizSwitchDescription(
        key=OverkizState.CORE_DEROGATION_ON_OFF,
        name="Temperature override",
        turn_on=OverkizCommand.SET_DEROGATION_ON_OFF_STATE,
        turn_on_args=OverkizCommandParam.ON,
        turn_off=OverkizCommand.SET_DEROGATION_ON_OFF_STATE,
        turn_off_args=OverkizCommandParam.OFF,
        is_on=lambda select_state: (
            select_state(OverkizState.CORE_DEROGATION_ON_OFF) == OverkizCommandParam.ON
        ),
        # The state also exists on other devices, where the switch is untested
        widget=UIWidget.ATLANTIC_PASS_APC_HEATING_AND_COOLING_ZONE,
    ),
]

SUPPORTED_STATES = {
    description.key: description for description in STATE_SWITCH_DESCRIPTIONS
}


PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OverkizDataConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Overkiz switch from a config entry."""
    data = entry.runtime_data

    entities = [
        OverkizSwitch(
            device.device_url,
            data.coordinator,
            description,
        )
        for device in data.platforms[Platform.SWITCH]
        if (
            description := SUPPORTED_DEVICES.get(device.widget)
            or SUPPORTED_DEVICES.get(device.ui_class)
        )
    ]

    for device in data.coordinator.data.values():
        if (
            device.widget in IGNORED_OVERKIZ_DEVICES
            or device.ui_class in IGNORED_OVERKIZ_DEVICES
        ):
            continue

        entities.extend(
            OverkizSwitch(
                device.device_url,
                data.coordinator,
                description,
            )
            for state in device.definition.states
            if (description := SUPPORTED_STATES.get(state))
            and description.widget in (None, device.widget)
            and device.supports_command(description.turn_on)
            and device.supports_command(description.turn_off)
        )

    async_add_entities(entities)


class OverkizSwitch(OverkizExecutableEntity, SwitchEntity):
    """Representation of an Overkiz Switch."""

    entity_description: OverkizSwitchDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return True if entity is on."""
        if self.entity_description.is_on:
            return self.entity_description.is_on(self.device.states.get_value)

        return None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self.executor.async_execute_command(
            self.entity_description.turn_on,
            self.entity_description.turn_on_args,
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self.executor.async_execute_command(
            self.entity_description.turn_off,
            self.entity_description.turn_off_args,
        )
