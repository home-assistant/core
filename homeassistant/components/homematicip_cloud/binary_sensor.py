"""Support for HomematicIP Cloud binary sensor."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from homematicip.base.enums import (
    BinaryBehaviorType,
    FunctionalChannelType,
    LockState,
    MultiModeInputMode,
    SmokeDetectorAlarmType,
    WindowState,
)
from homematicip.base.functionalChannels import FunctionalChannel, MultiModeInputChannel
from homematicip.device import (
    BaseDevice,
    FullFlushContactInterface,
    FullFlushContactInterface6,
    WiredInput32,
)
from homematicip.group import SecurityGroup, SecurityZoneGroup

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, SIGNAL_ARMING_BLOCKED
from .entity import HomematicipGenericEntity
from .hap import HomematicIPConfigEntry, HomematicipHAP

ATTR_ACCELERATION_SENSOR_MODE = "acceleration_sensor_mode"
ATTR_ACCELERATION_SENSOR_NEUTRAL_POSITION = "acceleration_sensor_neutral_position"
ATTR_ACCELERATION_SENSOR_SENSITIVITY = "acceleration_sensor_sensitivity"
ATTR_ACCELERATION_SENSOR_TRIGGER_ANGLE = "acceleration_sensor_trigger_angle"
ATTR_INTRUSION_ALARM = "intrusion_alarm"
ATTR_MOISTURE_DETECTED = "moisture_detected"
ATTR_MOTION_DETECTED = "motion_detected"
ATTR_POWER_MAINS_FAILURE = "power_mains_failure"
ATTR_PRESENCE_DETECTED = "presence_detected"
ATTR_SMOKE_DETECTOR_ALARM = "smoke_detector_alarm"
ATTR_TODAY_SUNSHINE_DURATION = "today_sunshine_duration_in_minutes"
ATTR_WATER_LEVEL_DETECTED = "water_level_detected"
ATTR_WINDOW_STATE = "window_state"

GROUP_ATTRIBUTES = {
    "moistureDetected": ATTR_MOISTURE_DETECTED,
    "motionDetected": ATTR_MOTION_DETECTED,
    "powerMainsFailure": ATTR_POWER_MAINS_FAILURE,
    "presenceDetected": ATTR_PRESENCE_DETECTED,
    "waterlevelDetected": ATTR_WATER_LEVEL_DETECTED,
}

SAM_DEVICE_ATTRIBUTES = {
    "accelerationSensorNeutralPosition": ATTR_ACCELERATION_SENSOR_NEUTRAL_POSITION,
    "accelerationSensorMode": ATTR_ACCELERATION_SENSOR_MODE,
    "accelerationSensorSensitivity": ATTR_ACCELERATION_SENSOR_SENSITIVITY,
    "accelerationSensorTriggerAngle": ATTR_ACCELERATION_SENSOR_TRIGGER_ANGLE,
}


@dataclass(frozen=True, kw_only=True)
class HmipBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a simple HomematicIP binary sensor on a functional channel."""

    value_fn: Callable[[FunctionalChannel], bool | None] = lambda _: None
    # for values the library reads only on the device
    device_value_fn: Callable[[BaseDevice], bool | None] | None = None
    exists_fn: Callable[[FunctionalChannel], bool] = lambda _: True
    # sensors that predate the lookup by channel type keep the fixed channel of
    # their unique id, even where the channel sits at another index
    unique_id_channel: int | None = None


MOTION_DESCRIPTION = HmipBinarySensorDescription(
    key="motion",
    device_class=BinarySensorDeviceClass.MOTION,
    value_fn=lambda channel: channel.motionDetected,
    unique_id_channel=1,
)

RAIN_DESCRIPTION = HmipBinarySensorDescription(
    key="rain",
    translation_key="raining",
    device_class=BinarySensorDeviceClass.MOISTURE,
    value_fn=lambda channel: channel.raining,
    unique_id_channel=1,
)

BATTERY_SENSOR_DESCRIPTION = HmipBinarySensorDescription(
    key="battery",
    device_class=BinarySensorDeviceClass.BATTERY,
    device_value_fn=lambda device: bool(getattr(device, "lowBat", None)),
)

SIMPLE_BINARY_SENSOR_DESCRIPTIONS: dict[
    FunctionalChannelType, tuple[HmipBinarySensorDescription, ...]
] = {
    FunctionalChannelType.MOTION_DETECTION_CHANNEL: (MOTION_DESCRIPTION,),
    FunctionalChannelType.PRESENCE_DETECTION_CHANNEL: (
        HmipBinarySensorDescription(
            key="presence",
            device_class=BinarySensorDeviceClass.PRESENCE,
            value_fn=lambda channel: channel.presenceDetected,
            unique_id_channel=1,
        ),
    ),
    FunctionalChannelType.SMOKE_DETECTOR_CHANNEL: (
        HmipBinarySensorDescription(
            key="smoke",
            device_class=BinarySensorDeviceClass.SMOKE,
            value_fn=lambda channel: (
                channel.smokeDetectorAlarmType == SmokeDetectorAlarmType.PRIMARY_ALARM
            ),
            unique_id_channel=1,
        ),
        HmipBinarySensorDescription(
            key="chamber_degraded",
            translation_key="chamber_degraded",
            device_class=BinarySensorDeviceClass.PROBLEM,
            value_fn=lambda channel: channel.chamberDegraded,
            # the library defaults the field, only the payload tells it was sent
            exists_fn=lambda channel: (
                "chamberDegraded" in getattr(channel, "_rawJSONData", {})
            ),
            unique_id_channel=1,
        ),
    ),
    FunctionalChannelType.WATER_SENSOR_CHANNEL: (
        HmipBinarySensorDescription(
            key="water",
            device_class=BinarySensorDeviceClass.MOISTURE,
            value_fn=lambda channel: (
                channel.moistureDetected or channel.waterlevelDetected
            ),
            unique_id_channel=1,
        ),
    ),
    FunctionalChannelType.BASE_WATER_SENSOR_CHANNEL: (
        HmipBinarySensorDescription(
            key="water",
            device_class=BinarySensorDeviceClass.MOISTURE,
            value_fn=lambda channel: channel.waterlevelDetected,
        ),
    ),
    FunctionalChannelType.RAIN_DETECTION_CHANNEL: (RAIN_DESCRIPTION,),
    FunctionalChannelType.WEATHER_SENSOR_PLUS_CHANNEL: (RAIN_DESCRIPTION,),
    FunctionalChannelType.WEATHER_SENSOR_PRO_CHANNEL: (RAIN_DESCRIPTION,),
    FunctionalChannelType.MAINS_FAILURE_CHANNEL: (
        HmipBinarySensorDescription(
            key="mains_failure",
            device_class=BinarySensorDeviceClass.POWER,
            value_fn=lambda channel: not channel.powerMainsFailure,
            unique_id_channel=1,
        ),
    ),
    FunctionalChannelType.INTERNAL_SWITCH_CHANNEL: (
        HmipBinarySensorDescription(
            key="heating",
            translation_key="heating",
            value_fn=lambda channel: (
                None if channel.valvePosition is None else channel.valvePosition > 0
            ),
            exists_fn=lambda channel: bool(channel.internalSwitchOutputEnabled),
        ),
    ),
    FunctionalChannelType.WATER_SUPPLY_STOP_CHANNEL: (
        HmipBinarySensorDescription(
            key="water_alarm",
            translation_key="water_alarm",
            device_class=BinarySensorDeviceClass.SAFETY,
            value_fn=lambda channel: channel.waterAlarmActive,
        ),
    ),
    FunctionalChannelType.DOOR_LOCK_SENSOR_CHANNEL: (
        HmipBinarySensorDescription(
            key="lock",
            device_class=BinarySensorDeviceClass.LOCK,
            value_fn=lambda channel: (
                None
                if channel.lockState is None
                else channel.lockState != LockState.LOCKED
            ),
            unique_id_channel=1,
        ),
    ),
}


def _create_simple_binary_sensors(
    hap: HomematicipHAP,
    device: BaseDevice,
) -> list[HomematicipGenericEntity]:
    """Create the described binary sensors for the channels of a device."""
    entities: list[HomematicipGenericEntity] = []
    keys: set[str] = set()
    for channel in sorted(device.functionalChannels, key=lambda ch: ch.index):
        for description in SIMPLE_BINARY_SENSOR_DESCRIPTIONS.get(
            channel.functionalChannelType, ()
        ):
            if not description.exists_fn(channel):
                continue
            # a second channel with the fixed channel would repeat its unique id
            entities.append(
                HomematicipSimpleBinarySensor(
                    hap, device, channel, description, description.key not in keys
                )
            )
            keys.add(description.key)

    if getattr(device, "lowBat", None) is not None and (
        base_channel := next(
            (channel for channel in device.functionalChannels if channel.index == 0),
            None,
        )
    ):
        entities.append(
            HomematicipSimpleBinarySensor(
                hap, device, base_channel, BATTERY_SENSOR_DESCRIPTION
            )
        )

    return entities


def _is_full_flush_lock_controller(device: object) -> bool:
    """Return whether the device reports a door lock sensor input, like the HmIP-FLC."""
    return (
        _get_channel_by_role(
            device, "MULTI_MODE_LOCK_INPUT_CHANNEL", "DOOR_LOCK_SENSOR"
        )
        is not None
    )


def _get_channel_by_role(
    device: object,
    functional_channel_type: str,
    channel_role: str,
) -> object | None:
    """Return the matching functional channel for the device."""
    for channel in getattr(device, "functionalChannels", []):
        channel_type = getattr(channel, "functionalChannelType", None)
        channel_type_name = getattr(channel_type, "name", channel_type)
        if channel_type_name != functional_channel_type:
            continue
        if getattr(channel, "channelRole", None) != channel_role:
            continue
        return channel
    return None


WEATHER_CHANNELS = (
    FunctionalChannelType.WEATHER_SENSOR_CHANNEL,
    FunctionalChannelType.WEATHER_SENSOR_PLUS_CHANNEL,
    FunctionalChannelType.WEATHER_SENSOR_PRO_CHANNEL,
)


# These read every input as a contact, also one set up as a key, as they always
# have. Other devices get a contact for an input set up as one.
CONTACT_INTERFACE_DEVICES = (FullFlushContactInterface, FullFlushContactInterface6)


def _is_contact_input(channel: FunctionalChannel) -> bool:
    """Return whether a multi mode input is set up as a contact."""
    return (
        getattr(channel, "multiModeInputMode", None)
        == MultiModeInputMode.BINARY_BEHAVIOR
        or getattr(channel, "channelRole", None) == "WINDOW_SENSOR"
    )


def _create_channel_binary_sensors(
    hap: HomematicipHAP, device: BaseDevice, channel: FunctionalChannel
) -> list[HomematicipGenericEntity]:
    """Create the binary sensors with their own class for a channel."""
    channel_type = channel.functionalChannelType
    index = channel.index
    if channel_type == FunctionalChannelType.ACCELERATION_SENSOR_CHANNEL:
        return [HomematicipAccelerationSensor(hap, device, index)]
    if channel_type == FunctionalChannelType.TILT_VIBRATION_SENSOR_CHANNEL:
        return [HomematicipTiltVibrationSensor(hap, device, index)]
    if channel_type == FunctionalChannelType.SHUTTER_CONTACT_CHANNEL:
        return [HomematicipShutterContact(hap, device, index)]
    if channel_type == FunctionalChannelType.ROTARY_HANDLE_CHANNEL:
        return [HomematicipShutterContact(hap, device, index, True)]
    if channel_type == FunctionalChannelType.CONTACT_INTERFACE_CHANNEL:
        return [HomematicipContactInterface(hap, device, index)]
    if channel_type == FunctionalChannelType.MULTI_MODE_INPUT_CHANNEL:
        if isinstance(device, CONTACT_INTERFACE_DEVICES) or not _is_contact_input(
            channel
        ):
            return []
        return [HomematicipMultiContactInterface(hap, device, channel_real_index=index)]
    if channel_type in WEATHER_CHANNELS:
        return [
            HomematicipStormSensor(hap, device, index),
            HomematicipSunshineSensor(hap, device, index),
        ]
    return []


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HomematicIPConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the HomematicIP Cloud binary sensor from a config entry."""
    hap = config_entry.runtime_data
    entities: list[HomematicipGenericEntity] = [
        HomematicipCloudConnectionSensor(hap),
        HomematicipArmingBlockedSensor(hap),
    ]
    for device in hap.home.devices:
        for channel in device.functionalChannels:
            entities.extend(_create_channel_binary_sensors(hap, device, channel))
        if isinstance(device, WiredInput32):
            entities.extend(
                HomematicipMultiContactInterface(
                    hap, device, channel_real_index=channel.index
                )
                for channel in device.functionalChannels
                if isinstance(channel, MultiModeInputChannel)
            )
        elif isinstance(device, FullFlushContactInterface6):
            entities.extend(
                HomematicipMultiContactInterface(hap, device, channel=channel)
                for channel in range(1, 7)
            )
        elif isinstance(device, FullFlushContactInterface):
            entities.append(HomematicipContactInterface(hap, device))
        entities.extend(_create_simple_binary_sensors(hap, device))

        if _is_full_flush_lock_controller(device):
            entities.append(HomematicipFullFlushLockControllerLocked(hap, device))
            entities.append(HomematicipFullFlushLockControllerGlassBreak(hap, device))

    for group in hap.home.groups:
        if isinstance(group, SecurityGroup):
            entities.append(HomematicipSecuritySensorGroup(hap, device=group))
        elif isinstance(group, SecurityZoneGroup):
            entities.append(HomematicipSecurityZoneSensorGroup(hap, device=group))

    async_add_entities(entities)


class HomematicipSimpleBinarySensor(HomematicipGenericEntity, BinarySensorEntity):
    """A simple HomematicIP binary sensor backed by an entity description."""

    entity_description: HmipBinarySensorDescription

    def __init__(
        self,
        hap: HomematicipHAP,
        device: BaseDevice,
        channel: FunctionalChannel,
        description: HmipBinarySensorDescription,
        keep_unique_id_channel: bool = True,
    ) -> None:
        """Initialize the described binary sensor."""
        super().__init__(
            hap,
            device,
            channel=channel.index,
            channel_real_index=channel.index,
            feature_id=description.key,
            use_description_name=True,
        )
        self.entity_description = description
        self._unique_id_channel = (
            description.unique_id_channel if keep_unique_id_channel else None
        )

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID."""
        if self._unique_id_channel is None:
            return super().unique_id
        return f"{self._device.id}_{self._unique_id_channel}_{self._feature_id}"

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the binary sensor is on."""
        description = self.entity_description
        if description.device_value_fn is not None:
            return description.device_value_fn(self._device)
        channel = self.functional_channel
        return description.value_fn(channel) if channel else None


class HomematicipCloudConnectionSensor(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of the HomematicIP cloud connection sensor."""

    _attr_translation_key = "cloud_connection"

    def __init__(self, hap: HomematicipHAP) -> None:
        """Initialize the cloud connection sensor."""
        super().__init__(hap, hap.home, feature_id="cloud_connection")

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device specific attributes."""
        # Merges into the existing HAP device registered in __init__.py.
        # Name must match __init__.py logic for has_entity_name to work.
        label = self._home.label or ""
        return DeviceInfo(
            identifiers={
                # Serial numbers of Homematic IP device
                (DOMAIN, self._home.id)
            },
            name=label,
        )

    @property
    @override
    def icon(self) -> str:
        """Return the icon of the access point entity."""
        return (
            "mdi:access-point-network"
            if self._home.connected
            else "mdi:access-point-network-off"
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if hap is connected to cloud."""
        return self._home.connected

    @property
    @override
    def available(self) -> bool:
        """Sensor is always available."""
        return True


class HomematicipArmingBlockedSensor(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of a refused arming attempt of the alarm control panel."""

    entity_description = BinarySensorEntityDescription(
        key="arming_blocked",
        translation_key="arming_blocked",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    )

    def __init__(self, hap: HomematicipHAP) -> None:
        """Initialize the arming blocked sensor."""
        super().__init__(
            hap,
            hap.home,
            feature_id=self.entity_description.key,
            use_description_name=True,
        )

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device specific attributes."""
        # the access point is registered before the platforms are set up
        return DeviceInfo(identifiers={(DOMAIN, self._home.id)})

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the last arming attempt was refused."""
        return self._hap.arming_blocked

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_ARMING_BLOCKED.format(self._hap.config_entry.entry_id),
                self.async_write_ha_state,
            )
        )


class HomematicipBaseActionSensor(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of the HomematicIP base action sensor."""

    _attr_device_class = BinarySensorDeviceClass.MOVING

    @property
    @override
    def is_on(self) -> bool:
        """Return true if acceleration is detected."""
        return self.get_channel_or_raise().accelerationSensorTriggered

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the acceleration sensor."""
        state_attr = super().extra_state_attributes

        channel = self.get_channel_or_raise()
        for attr, attr_key in SAM_DEVICE_ATTRIBUTES.items():
            if attr_value := getattr(channel, attr, None):
                state_attr[attr_key] = attr_value

        return state_attr


class HomematicipAccelerationSensor(HomematicipBaseActionSensor):
    """Representation of the HomematicIP acceleration sensor."""

    def __init__(self, hap: HomematicipHAP, device, channel_index: int) -> None:
        """Initialize the acceleration sensor."""
        super().__init__(
            hap, device, feature_id="acceleration", channel_real_index=channel_index
        )


class HomematicipTiltVibrationSensor(HomematicipBaseActionSensor):
    """Representation of the HomematicIP tilt vibration sensor."""

    def __init__(self, hap: HomematicipHAP, device, channel_index: int) -> None:
        """Initialize the tilt vibration sensor."""
        super().__init__(
            hap, device, feature_id="tilt_vibration", channel_real_index=channel_index
        )


class HomematicipMultiContactInterface(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of the HomematicIP multi room/area contact interface."""

    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(
        self,
        hap: HomematicipHAP,
        device,
        channel=1,
        is_multi_channel=True,
        channel_real_index=None,
        feature_id: str = "contact",
    ) -> None:
        """Initialize the multi contact entity."""
        super().__init__(
            hap,
            device,
            channel=channel,
            is_multi_channel=is_multi_channel,
            channel_real_index=channel_real_index,
            feature_id=feature_id,
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the contact interface is on/open."""
        channel = self.get_channel_or_raise()
        if channel.windowState is None:
            return None
        return channel.windowState != WindowState.CLOSED


class HomematicipContactInterface(HomematicipMultiContactInterface, BinarySensorEntity):
    """Representation of the HomematicIP contact interface."""

    def __init__(
        self, hap: HomematicipHAP, device, channel_index: int | None = None
    ) -> None:
        """Initialize the multi contact entity."""
        super().__init__(
            hap,
            device,
            is_multi_channel=False,
            channel_real_index=channel_index,
            feature_id="contact",
        )


class HomematicipShutterContact(HomematicipMultiContactInterface, BinarySensorEntity):
    """Representation of the HomematicIP shutter contact."""

    _attr_device_class = BinarySensorDeviceClass.DOOR

    def __init__(
        self,
        hap: HomematicipHAP,
        device,
        channel_index: int,
        has_additional_state: bool = False,
    ) -> None:
        """Initialize the shutter contact."""
        super().__init__(
            hap,
            device,
            is_multi_channel=False,
            channel_real_index=channel_index,
            feature_id="shutter_contact",
        )
        self.has_additional_state = has_additional_state

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the Shutter Contact."""
        state_attr = super().extra_state_attributes

        if self.has_additional_state:
            window_state = getattr(self.get_channel_or_raise(), "windowState", None)
            if window_state and window_state != WindowState.CLOSED:
                state_attr[ATTR_WINDOW_STATE] = window_state

        return state_attr


class HomematicipFullFlushLockControllerLocked(
    HomematicipGenericEntity, BinarySensorEntity
):
    """Representation of the HomematicIP full flush lock controller lock state."""

    _attr_device_class = BinarySensorDeviceClass.LOCK

    def __init__(self, hap: HomematicipHAP, device) -> None:
        """Initialize the full flush lock controller lock sensor."""
        super().__init__(hap, device, post="Locked", feature_id="lock_locked")

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the controlled lock is unlocked.

        Per HA's BinarySensorDeviceClass.LOCK contract, ON means
        unlocked / open and OFF means locked / closed.

        The mapping from the firmware-reported ``lockState`` depends on
        the channel's ``binaryBehaviorType``. With the default
        ``NORMALLY_OPEN`` wiring, the input goes ACTIVE (and lockState
        flips to ``LOCKED``) when the contact closes — i.e. when a
        magnetic door contact registers the door as closed. With
        ``NORMALLY_CLOSE`` the same physical event puts the input into
        the IDLE state (lockState ``UNLOCKED``). To present the same
        HA semantics regardless of which way the user wired the
        contact, ``lockState`` is interpreted relative to the
        configured behavior.
        """
        channel = _get_channel_by_role(
            self._device,
            "MULTI_MODE_LOCK_INPUT_CHANNEL",
            "DOOR_LOCK_SENSOR",
        )
        if channel is None:
            return False
        lock_state = getattr(channel, "lockState", None)
        is_locked_state = (
            getattr(lock_state, "name", lock_state) == LockState.LOCKED.name
        )
        binary_behavior = getattr(channel, "binaryBehaviorType", None)
        normally_close = (
            getattr(binary_behavior, "name", binary_behavior)
            == BinaryBehaviorType.NORMALLY_CLOSE.name
        )
        return is_locked_state if normally_close else not is_locked_state


class HomematicipFullFlushLockControllerGlassBreak(
    HomematicipGenericEntity, BinarySensorEntity
):
    """Representation of the HomematicIP full flush lock controller glass state."""

    _attr_device_class = BinarySensorDeviceClass.GLASS_BREAK

    def __init__(self, hap: HomematicipHAP, device) -> None:
        """Initialize the full flush lock controller glass break sensor."""
        super().__init__(hap, device, post="Glass break", feature_id="glass_break")

    @property
    @override
    def is_on(self) -> bool:
        """Return true if glass break has been detected."""
        channel = _get_channel_by_role(
            self._device,
            "MULTI_MODE_LOCK_INPUT_CHANNEL",
            "DOOR_LOCK_SENSOR",
        )
        if channel is None:
            return False
        return bool(getattr(channel, "glassBroken", False))


class HomematicipStormSensor(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of the HomematicIP storm sensor."""

    def __init__(self, hap: HomematicipHAP, device, channel_index: int) -> None:
        """Initialize storm sensor."""
        super().__init__(
            hap, device, "Storm", channel_real_index=channel_index, feature_id="storm"
        )

    @property
    @override
    def icon(self) -> str:
        """Return the icon."""
        return "mdi:weather-windy" if self.is_on else "mdi:pinwheel-outline"

    @property
    @override
    def is_on(self) -> bool:
        """Return true, if storm is detected."""
        return self.get_channel_or_raise().storm


class HomematicipSunshineSensor(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of the HomematicIP sunshine sensor."""

    _attr_device_class = BinarySensorDeviceClass.LIGHT

    def __init__(self, hap: HomematicipHAP, device, channel_index: int) -> None:
        """Initialize sunshine sensor."""
        super().__init__(
            hap,
            device,
            post="Sunshine",
            channel_real_index=channel_index,
            feature_id="sunshine",
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if sun is shining."""
        return self.get_channel_or_raise().sunshine

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the illuminance sensor."""
        state_attr = super().extra_state_attributes

        today_sunshine_duration = getattr(
            self.get_channel_or_raise(), "todaySunshineDuration", None
        )
        if today_sunshine_duration:
            state_attr[ATTR_TODAY_SUNSHINE_DURATION] = today_sunshine_duration

        return state_attr


class HomematicipSecurityZoneSensorGroup(HomematicipGenericEntity, BinarySensorEntity):
    """Representation of the HomematicIP security zone sensor group."""

    _attr_has_entity_name = False
    _attr_device_class = BinarySensorDeviceClass.SAFETY

    def __init__(
        self,
        hap: HomematicipHAP,
        device,
        post: str = "SecurityZone",
        feature_id: str = "security_zone",
    ) -> None:
        """Initialize security zone group."""
        device.modelType = f"HmIP-{post}"
        super().__init__(hap, device, post=post, feature_id=feature_id)

    @property
    @override
    def available(self) -> bool:
        """Security-Group available."""
        # A security-group must be available, and should not be affected by
        # the individual availability of group members.
        return True

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the security zone group."""
        state_attr = super().extra_state_attributes

        for attr, attr_key in GROUP_ATTRIBUTES.items():
            if attr_value := getattr(self._device, attr, None):
                state_attr[attr_key] = attr_value

        window_state = getattr(self._device, "windowState", None)
        if window_state and window_state != WindowState.CLOSED:
            state_attr[ATTR_WINDOW_STATE] = str(window_state)

        return state_attr

    @property
    @override
    def is_on(self) -> bool:
        """Return true if security issue detected."""
        if (
            self._device.motionDetected
            or self._device.presenceDetected
            or self._device.unreach
            or self._device.sabotage
        ):
            return True

        if (
            self._device.windowState is not None
            and self._device.windowState != WindowState.CLOSED
        ):
            return True
        return False


class HomematicipSecuritySensorGroup(
    HomematicipSecurityZoneSensorGroup, BinarySensorEntity
):
    """Representation of the HomematicIP security group."""

    def __init__(self, hap: HomematicipHAP, device) -> None:
        """Initialize security group."""
        super().__init__(hap, device, post="Sensors", feature_id="security")

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the security group."""
        state_attr = super().extra_state_attributes

        smoke_detector_at = getattr(self._device, "smokeDetectorAlarmType", None)
        if smoke_detector_at:
            if smoke_detector_at == SmokeDetectorAlarmType.PRIMARY_ALARM:
                state_attr[ATTR_SMOKE_DETECTOR_ALARM] = str(smoke_detector_at)
            if smoke_detector_at == SmokeDetectorAlarmType.INTRUSION_ALARM:
                state_attr[ATTR_INTRUSION_ALARM] = str(smoke_detector_at)
        return state_attr

    @property
    @override
    def is_on(self) -> bool:
        """Return true if safety issue detected."""
        if super().is_on:
            # parent is on
            return True

        if (
            self._device.powerMainsFailure
            or self._device.moistureDetected
            or self._device.waterlevelDetected
            or self._device.lowBat
            or self._device.dutyCycle
        ):
            return True

        if (
            self._device.smokeDetectorAlarmType is not None
            and self._device.smokeDetectorAlarmType != SmokeDetectorAlarmType.IDLE_OFF
        ):
            return True

        return False
