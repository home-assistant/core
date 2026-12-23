"""Support for Motionblinds using their WLAN API."""

from collections.abc import Callable
import logging
from typing import Any, override

from motionblinds import BlindType

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
    CoverServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    ATTR_ABSOLUTE_POSITION,
    ATTR_WIDTH,
    UPDATE_DELAY_STOP,
    MotionBlindsServiceArgument,
)
from .coordinator import MotionBlindsConfigEntry
from .entity import MotionCoordinatorEntity

_LOGGER = logging.getLogger(__name__)


POSITION_DEVICE_MAP = {
    BlindType.RollerBlind: CoverDeviceClass.SHADE,
    BlindType.RomanBlind: CoverDeviceClass.SHADE,
    BlindType.HoneycombBlind: CoverDeviceClass.SHADE,
    BlindType.DimmingBlind: CoverDeviceClass.SHADE,
    BlindType.DayNightBlind: CoverDeviceClass.SHADE,
    BlindType.RollerShutter: CoverDeviceClass.SHUTTER,
    BlindType.Switch: CoverDeviceClass.SHUTTER,
    BlindType.RollerGate: CoverDeviceClass.GATE,
    BlindType.Awning: CoverDeviceClass.AWNING,
    BlindType.Curtain: CoverDeviceClass.CURTAIN,
    BlindType.CurtainLeft: CoverDeviceClass.CURTAIN,
    BlindType.CurtainRight: CoverDeviceClass.CURTAIN,
    BlindType.SkylightBlind: CoverDeviceClass.SHADE,
    BlindType.InsectScreen: CoverDeviceClass.SHADE,
    BlindType.RadioReceiver: CoverDeviceClass.SHADE,
}

TILT_DEVICE_MAP = {
    BlindType.VenetianBlind: CoverDeviceClass.BLIND,
    BlindType.ShangriLaBlind: CoverDeviceClass.BLIND,
    BlindType.DoubleRoller: CoverDeviceClass.SHADE,
    BlindType.DualShade: CoverDeviceClass.SHADE,
    BlindType.VerticalBlind: CoverDeviceClass.BLIND,
    BlindType.VerticalBlindLeft: CoverDeviceClass.BLIND,
    BlindType.VerticalBlindRight: CoverDeviceClass.BLIND,
    BlindType.RollerTiltMotor: CoverDeviceClass.BLIND,
}

TILT_ONLY_DEVICE_MAP = {
    BlindType.WoodShutter: CoverDeviceClass.BLIND,
}

TDBU_DEVICE_MAP = {
    BlindType.TopDownBottomUp: CoverDeviceClass.SHADE,
    BlindType.TriangleBlind: CoverDeviceClass.BLIND,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MotionBlindsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Motion Blind from a config entry."""
    entities: list[MotionBaseDevice] = []
    coordinator = config_entry.runtime_data
    motion_gateway = coordinator.gateway

    for blind in motion_gateway.device_list.values():
        if blind.type in POSITION_DEVICE_MAP:
            entities.append(
                MotionPositionDevice(
                    coordinator,
                    blind,
                    POSITION_DEVICE_MAP[blind.type],
                )
            )

        elif blind.type in TILT_DEVICE_MAP:
            entities.append(
                MotionTiltDevice(
                    coordinator,
                    blind,
                    TILT_DEVICE_MAP[blind.type],
                )
            )

        elif blind.type in TILT_ONLY_DEVICE_MAP:
            entities.append(
                MotionTiltOnlyDevice(
                    coordinator,
                    blind,
                    TILT_ONLY_DEVICE_MAP[blind.type],
                )
            )

        elif blind.type in TDBU_DEVICE_MAP:
            entities.append(
                MotionTDBUDevice(
                    coordinator,
                    blind,
                    TDBU_DEVICE_MAP[blind.type],
                    "Top",
                )
            )
            entities.append(
                MotionTDBUDevice(
                    coordinator,
                    blind,
                    TDBU_DEVICE_MAP[blind.type],
                    "Bottom",
                )
            )
            entities.append(
                MotionTDBUDevice(
                    coordinator,
                    blind,
                    TDBU_DEVICE_MAP[blind.type],
                    "Combined",
                )
            )

        else:
            _LOGGER.warning(
                "Blind type '%s' not yet supported, assuming RollerBlind",
                blind.blind_type,
            )
            entities.append(
                MotionPositionDevice(
                    coordinator,
                    blind,
                    POSITION_DEVICE_MAP[BlindType.RollerBlind],
                )
            )

    async_add_entities(entities)


class MotionBaseDevice(MotionCoordinatorEntity, CoverEntity):
    """Representation of a Motionblinds Device."""

    _restore_tilt = False

    def __init__(self, coordinator, blind, device_class) -> None:
        """Initialize the blind."""
        super().__init__(coordinator, blind)

        self._attr_device_class = device_class
        self._attr_unique_id = blind.mac

    @property
    def _inverted(self) -> bool:
        """Return if the position and open/close directions are inverted.

        An awning is open when it is extended, which is the opposite direction
        of a regular shade. The device class set by the user takes precedence.
        """
        device_class: str | None = self.device_class
        if self.registry_entry is not None and self.registry_entry.device_class:
            device_class = self.registry_entry.device_class
        return device_class == CoverDeviceClass.AWNING

    def _convert_position(self, position: int) -> int:
        """Convert a position between the Motionblinds and Home Assistant scale.

        Motionblinds uses 0 for fully up and 100 for fully down. In Home Assistant
        0 is closed and 100 is open, where open is fully up for a regular cover
        and fully down (extended) for an awning.
        """
        if self._inverted:
            return position
        return 100 - position

    @property
    def _open_command(self) -> Callable[..., None]:
        """Return the Motionblinds command that opens the cover."""
        return self._blind.Close if self._inverted else self._blind.Open

    @property
    def _close_command(self) -> Callable[..., None]:
        """Return the Motionblinds command that closes the cover."""
        return self._blind.Open if self._inverted else self._blind.Close

    @property
    @override
    def current_cover_position(self) -> int | None:
        """Return current position of cover.

        None is unknown, 0 is closed, 100 is open.
        """
        if self._blind.position is None:
            return None
        return self._convert_position(self._blind.position)

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed or not."""
        if self._blind.position is None:
            return None
        return self._convert_position(self._blind.position) == 0

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._open_command)
        await self.async_request_position_till_stop()

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._close_command)
        await self.async_request_position_till_stop()

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        position = kwargs[CoverServiceArgument.POSITION]
        async with self._api_lock:
            await self.hass.async_add_executor_job(
                self._blind.Set_position,
                self._convert_position(position),
                None,
                self._restore_tilt,
            )
        await self.async_request_position_till_stop()

    async def async_set_absolute_position(self, **kwargs):
        """Move the cover to a specific absolute position (see TDBU)."""
        position = kwargs[MotionBlindsServiceArgument.ABSOLUTE_POSITION]
        angle = kwargs.get(MotionBlindsServiceArgument.TILT_POSITION)
        if angle is not None:
            angle = angle * 180 / 100
            angle = 180 - angle
        async with self._api_lock:
            await self.hass.async_add_executor_job(
                self._blind.Set_position,
                self._convert_position(position),
                angle,
                self._restore_tilt,
            )
        await self.async_request_position_till_stop()

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._blind.Stop)

        await self.async_request_position_till_stop(delay=UPDATE_DELAY_STOP)


class MotionPositionDevice(MotionBaseDevice):
    """Representation of a Motion Blind Device."""

    _attr_name = None


class MotionTiltDevice(MotionPositionDevice):
    """Representation of a Motionblinds Device."""

    _restore_tilt = True

    @property
    @override
    def supported_features(self) -> CoverEntityFeature:
        """Flag supported features."""
        supported_features = (
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
            | CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.STOP_TILT
        )

        if self.current_cover_position is not None:
            supported_features |= CoverEntityFeature.SET_POSITION

        if self.current_cover_tilt_position is not None:
            supported_features |= CoverEntityFeature.SET_TILT_POSITION

        return supported_features

    @property
    @override
    def current_cover_tilt_position(self) -> int | None:
        """Return current tilt position of cover.

        None is unknown, 0 and 100 are the two ends of the rotation of the slats.
        tilt_start_angle and tilt_end_angle describe the angle of the slats.
        """
        if self._blind.angle is None:
            return None
        return round(100 - (self._blind.angle * 100 / 180))

    @property
    @override
    def tilt_start_angle(self) -> int | None:
        """Return the angle of the slats at tilt 0."""
        return -90

    @property
    @override
    def tilt_end_angle(self) -> int | None:
        """Return the angle of the slats at tilt 100.

        Slats that rotate 180 degrees are closed at both ends and open in the
        middle, slats that rotate 90 degrees are open at tilt 100.
        """
        if self._blind.max_angle == 90:
            return 0
        return 90

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed or not."""
        if self._blind.position is None:
            return None
        return self._convert_position(self._blind.position) <= 5

    async def _async_set_tilt_position(
        self, tilt_position: int, *, skip_if_closed: bool = False
    ) -> None:
        """Move the cover tilt to a specific position."""
        angle = 180 - tilt_position * 180 / 100
        async with self._api_lock:
            if (
                skip_if_closed
                and self._requesting_position is None
                and self._is_tilt_closed()
            ):
                # Slats that rotate 180 degrees are closed at both ends,
                # leave them where they are when they are already closed.
                # While the position is still being requested the blind may
                # be moving and the reported angle can not be trusted.
                return
            await self.hass.async_add_executor_job(self._blind.Set_angle, angle)
            await self.async_request_position_till_stop()

    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        if self.current_cover_tilt_position is not None:
            await self._async_set_tilt_position(self._resolved_open_tilt_position())
        else:
            async with self._api_lock:
                await self.hass.async_add_executor_job(self._blind.Jog_up)

    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        if self.current_cover_tilt_position is not None:
            await self._async_set_tilt_position(
                self._resolved_closed_tilt_positions()[0], skip_if_closed=True
            )
        else:
            async with self._api_lock:
                await self.hass.async_add_executor_job(self._blind.Jog_down)

    @override
    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        await self._async_set_tilt_position(kwargs[CoverServiceArgument.TILT_POSITION])

    @override
    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._blind.Stop)

        await self.async_request_position_till_stop(delay=UPDATE_DELAY_STOP)


class MotionTiltOnlyDevice(MotionTiltDevice):
    """Representation of a Motionblinds Device."""

    _restore_tilt = False

    @property
    @override
    def supported_features(self) -> CoverEntityFeature:
        """Flag supported features."""
        supported_features = (
            CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.STOP_TILT
        )

        if self.current_cover_tilt_position is not None:
            supported_features |= CoverEntityFeature.SET_TILT_POSITION

        return supported_features

    @property
    @override
    def current_cover_position(self) -> None:
        """Return current position of cover."""
        return None

    @property
    @override
    def current_cover_tilt_position(self) -> int | None:
        """Return current angle of cover.

        None is unknown, 0 is closed/minimum tilt, 100 is fully open/maximum tilt.
        """
        if self._blind.position is None:
            if self._blind.angle is None:
                return None
            return round(100 - (self._blind.angle * 100 / 180))

        return 100 - self._blind.position

    @property
    @override
    def tilt_start_angle(self) -> None:
        """Return the angle of the slats at tilt 0, which is not known."""
        return None

    @property
    @override
    def tilt_end_angle(self) -> None:
        """Return the angle of the slats at tilt 100, which is not known."""
        return None

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed or not."""
        if self._blind.position is None:
            if self._blind.angle is None:
                return None
            return self._blind.angle == 180

        return self._blind.position == 100

    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._blind.Open)

        await self.async_request_position_till_stop()

    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._blind.Close)

        await self.async_request_position_till_stop()

    @override
    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        angle = kwargs[CoverServiceArgument.TILT_POSITION]
        if self._blind.position is None:
            angle = angle * 180 / 100
            async with self._api_lock:
                await self.hass.async_add_executor_job(
                    self._blind.Set_angle, 180 - angle
                )
        else:
            async with self._api_lock:
                await self.hass.async_add_executor_job(
                    self._blind.Set_position, 100 - angle
                )

        await self.async_request_position_till_stop()

    @override
    async def async_set_absolute_position(self, **kwargs):
        """Move the cover to a specific absolute position (see TDBU)."""
        angle = kwargs.get(MotionBlindsServiceArgument.TILT_POSITION)
        if angle is None:
            return

        if self._blind.position is None:
            angle = angle * 180 / 100
            async with self._api_lock:
                await self.hass.async_add_executor_job(
                    self._blind.Set_angle, 180 - angle
                )
        else:
            async with self._api_lock:
                await self.hass.async_add_executor_job(
                    self._blind.Set_position, 100 - angle
                )

        await self.async_request_position_till_stop()


class MotionTDBUDevice(MotionBaseDevice):
    """Representation of a Motion Top Down Bottom Up blind Device."""

    def __init__(self, coordinator, blind, device_class, motor) -> None:
        """Initialize the blind."""
        super().__init__(coordinator, blind, device_class)
        self._motor = motor
        self._motor_key = motor[0]
        self._attr_translation_key = motor.lower()
        self._attr_unique_id = f"{blind.mac}-{motor}"

        if self._motor not in ["Bottom", "Top", "Combined"]:
            _LOGGER.error("Unknown motor '%s'", self._motor)

    @property
    @override
    def current_cover_position(self) -> int | None:
        """Return current position of cover.

        None is unknown, 0 is closed, 100 is open.
        """
        if self._blind.scaled_position is None:
            return None

        return self._convert_position(self._blind.scaled_position[self._motor_key])

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed or not."""
        if self._blind.position is None:
            return None

        if self._motor == "Combined":
            return self._blind.width == (0 if self._inverted else 100)

        return self._convert_position(self._blind.position[self._motor_key]) == 0

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return device specific state attributes."""
        attributes = {}
        if self._blind.position is not None:
            attributes[ATTR_ABSOLUTE_POSITION] = self._convert_position(
                self._blind.position[self._motor_key]
            )
        if self._blind.width is not None:
            attributes[ATTR_WIDTH] = self._blind.width
        return attributes

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._open_command, self._motor_key)
        await self.async_request_position_till_stop()

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._close_command, self._motor_key)
        await self.async_request_position_till_stop()

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific scaled position."""
        position = kwargs[CoverServiceArgument.POSITION]
        async with self._api_lock:
            await self.hass.async_add_executor_job(
                self._blind.Set_scaled_position,
                self._convert_position(position),
                self._motor_key,
            )
        await self.async_request_position_till_stop()

    @override
    async def async_set_absolute_position(self, **kwargs):
        """Move the cover to a specific absolute position."""
        position = kwargs[MotionBlindsServiceArgument.ABSOLUTE_POSITION]
        target_width = kwargs.get(MotionBlindsServiceArgument.WIDTH)

        async with self._api_lock:
            await self.hass.async_add_executor_job(
                self._blind.Set_position,
                self._convert_position(position),
                self._motor_key,
                target_width,
            )

        await self.async_request_position_till_stop()

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        async with self._api_lock:
            await self.hass.async_add_executor_job(self._blind.Stop, self._motor_key)

        await self.async_request_position_till_stop(delay=UPDATE_DELAY_STOP)
