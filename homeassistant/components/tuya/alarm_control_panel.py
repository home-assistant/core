"""Support for Tuya Alarm."""

from dataclasses import dataclass
from typing import override

from tuya_device_handlers.definition.alarm_control_panel import (
    AlarmControlPanelDefinition,
    get_default_definition,
)
from tuya_device_handlers.device import TuyaDevice
from tuya_device_handlers.helpers.homeassistant import (
    TuyaAlarmControlPanelAction,
    TuyaAlarmControlPanelState,
)
from tuya_sharing import Manager

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityDescription,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import TUYA_DISCOVERY_NEW, DeviceCategory, DPCode
from .coordinator import TuyaConfigEntry
from .entity import TuyaEntity, TuyaEntityDescription


@dataclass(frozen=True)
class TuyaAlarmControlPanelEntityDescription(
    TuyaEntityDescription, AlarmControlPanelEntityDescription
):
    """Describes a Tuya alarm control panel entity."""


ALARM: dict[str, TuyaAlarmControlPanelEntityDescription] = {
    DeviceCategory.MAL: TuyaAlarmControlPanelEntityDescription(
        key=DPCode.MASTER_MODE,
        name="Alarm",
    ),
    DeviceCategory.WG2: TuyaAlarmControlPanelEntityDescription(
        key=DPCode.MASTER_MODE,
        name="Alarm",
    ),
}

_TUYA_TO_HA_STATE_MAPPINGS = {
    TuyaAlarmControlPanelState.DISARMED: AlarmControlPanelState.DISARMED,
    TuyaAlarmControlPanelState.ARMED_HOME: AlarmControlPanelState.ARMED_HOME,
    TuyaAlarmControlPanelState.ARMED_AWAY: AlarmControlPanelState.ARMED_AWAY,
    TuyaAlarmControlPanelState.ARMED_NIGHT: AlarmControlPanelState.ARMED_NIGHT,
    TuyaAlarmControlPanelState.ARMED_VACATION: AlarmControlPanelState.ARMED_VACATION,
    TuyaAlarmControlPanelState.ARMED_CUSTOM_BYPASS: (
        AlarmControlPanelState.ARMED_CUSTOM_BYPASS
    ),
    TuyaAlarmControlPanelState.PENDING: AlarmControlPanelState.PENDING,
    TuyaAlarmControlPanelState.ARMING: AlarmControlPanelState.ARMING,
    TuyaAlarmControlPanelState.DISARMING: AlarmControlPanelState.DISARMING,
    TuyaAlarmControlPanelState.TRIGGERED: AlarmControlPanelState.TRIGGERED,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TuyaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Tuya alarm dynamically through Tuya discovery."""
    listener = entry.runtime_data
    manager = listener.manager

    @callback
    def async_discover_device(device_ids: list[str]) -> None:
        """Discover and add a discovered Tuya siren."""
        entities: list[TuyaAlarmEntity] = []
        for device_id in device_ids:
            device = listener.devices[device_id]
            if (description := ALARM.get(device.category)) and (
                definition := get_default_definition(device)
            ):
                entities.append(
                    TuyaAlarmEntity(device, manager, description, definition)
                )
        async_add_entities(entities)

    async_discover_device([*listener.devices])

    entry.async_on_unload(
        async_dispatcher_connect(hass, TUYA_DISCOVERY_NEW, async_discover_device)
    )


class TuyaAlarmEntity(TuyaEntity, AlarmControlPanelEntity):
    """Tuya Alarm Entity."""

    _attr_name = None
    _attr_code_arm_required = False

    def __init__(
        self,
        device: TuyaDevice,
        device_manager: Manager,
        description: TuyaAlarmControlPanelEntityDescription,
        definition: AlarmControlPanelDefinition,
    ) -> None:
        """Init Tuya Alarm."""
        super().__init__(device, device_manager, description)
        self._action_wrapper = definition.action_wrapper
        self._changed_by_wrapper = definition.changed_by_wrapper
        self._state_wrapper = definition.state_wrapper

        # Determine supported modes
        if TuyaAlarmControlPanelAction.ARM_HOME in definition.action_wrapper.options:
            self._attr_supported_features |= AlarmControlPanelEntityFeature.ARM_HOME
        if TuyaAlarmControlPanelAction.ARM_AWAY in definition.action_wrapper.options:
            self._attr_supported_features |= AlarmControlPanelEntityFeature.ARM_AWAY
        if TuyaAlarmControlPanelAction.TRIGGER in definition.action_wrapper.options:
            self._attr_supported_features |= AlarmControlPanelEntityFeature.TRIGGER

    @property
    @override
    def alarm_state(self) -> AlarmControlPanelState | None:
        """Return the state of the device."""
        tuya_value = self._read_wrapper(self._state_wrapper)
        return _TUYA_TO_HA_STATE_MAPPINGS.get(tuya_value) if tuya_value else None

    @property
    @override
    def changed_by(self) -> str | None:
        """Last change triggered by."""
        return self._read_wrapper(self._changed_by_wrapper)

    @override
    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Send Disarm command."""
        await self._async_send_wrapper_updates(
            self._action_wrapper, TuyaAlarmControlPanelAction.DISARM
        )

    @override
    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Send Home command."""
        await self._async_send_wrapper_updates(
            self._action_wrapper, TuyaAlarmControlPanelAction.ARM_HOME
        )

    @override
    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Send Arm command."""
        await self._async_send_wrapper_updates(
            self._action_wrapper, TuyaAlarmControlPanelAction.ARM_AWAY
        )

    @override
    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Send SOS command."""
        await self._async_send_wrapper_updates(
            self._action_wrapper, TuyaAlarmControlPanelAction.TRIGGER
        )
