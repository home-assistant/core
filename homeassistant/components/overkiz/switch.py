"""Support for Overkiz switches."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, override

from pyoverkiz.enums import OverkizCommand, OverkizCommandParam, OverkizState
from pyoverkiz.enums.ui import UIClass, UIWidget
from pyoverkiz.models import Command
from pyoverkiz.types import StateType as OverkizStateType

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from . import OverkizDataConfigEntry
from .const import IGNORED_OVERKIZ_DEVICES, LOGGER
from .entity import OverkizExecutableEntity
from .executor import OverkizExecutor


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
    # Commands sent a while after the switch command, for states the device does
    # not report by itself
    refresh: tuple[OverkizCommand, ...] = ()
    # Send them to the linked device with this index (same base URL) instead
    refresh_device_index: int | None = None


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

# The zone does not report its new target temperature and profile by itself, and
# a refresh returns the previous values until the zone has worked them out again.
# The zone's own refresh commands complete but leave its states unchanged; the
# zone control's refresh of all its zones does report them.
REFRESH_DELAY = timedelta(seconds=60)
ZONE_CONTROL_DEVICE_INDEX = 1
ZONE_REFRESH_COMMANDS = (
    OverkizCommand.REFRESH_ZONES_TARGET_TEMPERATURE,
    OverkizCommand.REFRESH_ZONES_PASS_APC_HEATING_PROFILE,
    OverkizCommand.REFRESH_ZONES_PASS_APC_COOLING_PROFILE,
)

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
        refresh=ZONE_REFRESH_COMMANDS,
        refresh_device_index=ZONE_CONTROL_DEVICE_INDEX,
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
        refresh=ZONE_REFRESH_COMMANDS,
        refresh_device_index=ZONE_CONTROL_DEVICE_INDEX,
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
        refresh=ZONE_REFRESH_COMMANDS,
        refresh_device_index=ZONE_CONTROL_DEVICE_INDEX,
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
    _cancel_refresh: CALLBACK_TYPE | None = None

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
        await self._async_execute(
            self.entity_description.turn_on,
            self.entity_description.turn_on_args,
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self._async_execute(
            self.entity_description.turn_off,
            self.entity_description.turn_off_args,
        )

    async def _async_execute(
        self, command: str, args: OverkizStateType | list[OverkizStateType] | None
    ) -> None:
        """Send the command and plan the refresh commands of the description."""
        await self.executor.async_execute_command(command, args)

        if not self.entity_description.refresh:
            return

        if self._cancel_refresh:
            self._cancel_refresh()
        self._cancel_refresh = async_call_later(
            self.hass, REFRESH_DELAY, self._async_refresh
        )

    async def _async_refresh(self, _: datetime) -> None:
        """Ask the device for the states it does not report by itself."""
        self._cancel_refresh = None
        executor = self.executor
        if (index := self.entity_description.refresh_device_index) is not None:
            if (device := self.executor.linked_device(index)) is None:
                return
            executor = OverkizExecutor(device.device_url, self.coordinator)
        commands = [
            Command(name=refresh)
            for refresh in self.entity_description.refresh
            if executor.device.supports_command(refresh)
        ]
        if not commands:
            return
        try:
            await executor.async_execute_commands(commands)
        except HomeAssistantError as err:
            LOGGER.debug("Refresh for %s failed: %s", self.entity_id, err)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel a planned refresh."""
        if self._cancel_refresh:
            self._cancel_refresh()
            self._cancel_refresh = None
        await super().async_will_remove_from_hass()
