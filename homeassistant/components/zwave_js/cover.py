"""Support for Z-Wave cover devices."""

from typing import Any, cast, override

from zwave_js_server.const import (
    CURRENT_STATE_PROPERTY,
    CURRENT_VALUE_PROPERTY,
    SET_VALUE_SUCCESS,
    TARGET_STATE_PROPERTY,
    TARGET_VALUE_PROPERTY,
    CommandClass,
    SetValueStatus,
)
from zwave_js_server.const.command_class.barrier_operator import BarrierState
from zwave_js_server.const.command_class.multilevel_switch import (
    COVER_ON_PROPERTY,
    COVER_OPEN_PROPERTY,
    COVER_UP_PROPERTY,
)
from zwave_js_server.const.command_class.window_covering import (
    NO_POSITION_PROPERTY_KEYS,
    NO_POSITION_SUFFIX,
    WINDOW_COVERING_LEVEL_CHANGE_DOWN_PROPERTY,
    WINDOW_COVERING_LEVEL_CHANGE_UP_PROPERTY,
    SlatStates,
    WindowCoveringPropertyKey,
)
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.value import Value as ZwaveValue

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityDescription,
    CoverEntityFeature,
    CoverServiceArgument,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    COVER_POSITION_PROPERTY_KEYS,
    COVER_TILT_PROPERTY_KEYS,
    DOMAIN,
    SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
    SWITCH_MULTILEVEL_TARGET_VALUE_SCHEMA,
)
from .discovery_data_template import CoverTiltDataTemplate
from .entity import NewZwaveDiscoveryInfo, ZWaveBaseEntity
from .models import (
    NewZWaveDiscoverySchema,
    ValueType,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
    ZwaveValueID,
)

PARALLEL_UPDATES = 0

HORIZONTAL_POSITION_PROPERTY_KEYS = {
    WindowCoveringPropertyKey.OUTBOUND_LEFT,
    WindowCoveringPropertyKey.OUTBOUND_LEFT_NO_POSITION,
    WindowCoveringPropertyKey.OUTBOUND_RIGHT,
    WindowCoveringPropertyKey.OUTBOUND_RIGHT_NO_POSITION,
    WindowCoveringPropertyKey.INBOUND_LEFT,
    WindowCoveringPropertyKey.INBOUND_LEFT_NO_POSITION,
    WindowCoveringPropertyKey.INBOUND_RIGHT,
    WindowCoveringPropertyKey.INBOUND_RIGHT_NO_POSITION,
    WindowCoveringPropertyKey.INBOUND_LEFT_RIGHT,
    WindowCoveringPropertyKey.INBOUND_LEFT_RIGHT_NO_POSITION,
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave Cover from Config Entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_cover(info: NewZwaveDiscoveryInfo) -> None:
        """Add Z-Wave cover."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        async_add_entities([info.entity_class(config_entry, driver, info)])

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{COVER_DOMAIN}",
            async_add_cover,
        )
    )


class CoverPositionMixin(ZWaveBaseEntity, CoverEntity):
    """Mix-in class for cover with position support."""

    _current_position_value: ZwaveValue | None = None
    _target_position_value: ZwaveValue | None = None
    _stop_position_value: ZwaveValue | None = None
    # Remember whether the moving state can be tracked reliably for this device.
    _moving_state_disabled: bool = False

    def _set_position_values(
        self,
        current_value: ZwaveValue,
        target_value: ZwaveValue | None = None,
        stop_value: ZwaveValue | None = None,
    ) -> None:
        """Set values for position."""
        self._attr_supported_features = (
            (self._attr_supported_features or 0)
            | CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.SET_POSITION
        )
        self._current_position_value = current_value
        self._target_position_value = target_value or self.get_zwave_value(
            TARGET_VALUE_PROPERTY, value_property_key=current_value.property_key
        )

        if stop_value:
            self._stop_position_value = stop_value
            self._attr_supported_features |= CoverEntityFeature.STOP

    def percent_to_zwave_position(self, value: int) -> int:
        """Convert position in 0-100 scale to closed_value-open_value scale."""
        return (
            round(max(min(1, (value / 100)), 0) * self._position_range)
            + self._fully_closed_position
        )

    def zwave_to_percent_position(self, value: int) -> int:
        """Convert closed_value-open_value scale to position in 0-100 scale."""
        return round(
            ((value - self._fully_closed_position) / self._position_range) * 100
        )

    @property
    def _fully_open_position(self) -> int:
        """Return value that represents fully opened position."""
        max_ = self.info.primary_value.metadata.max
        return 99 if max_ is None else int(max_)

    @property
    def _fully_closed_position(self) -> int:
        """Return value that represents fully closed position."""
        min_ = self.info.primary_value.metadata.min
        return 0 if min_ is None else int(min_)

    @property
    def _position_range(self) -> int:
        """Return range between fully opened and fully closed position."""
        return self._fully_open_position - self._fully_closed_position

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return true if cover is closed."""
        if not (value := self._current_position_value) or value.value is None:
            return None
        return bool(value.value == self._fully_closed_position)

    @callback
    @override
    def on_value_update(self) -> None:
        """Clear moving state when current position reaches target."""
        if not self._attr_is_opening and not self._attr_is_closing:
            return

        if (current := self._current_position_value) is None or current.value is None:
            return

        if (
            (t := self._target_position_value) is not None
            and t.value is not None
            and current.value == t.value
        ):
            self._attr_is_opening = False
            self._attr_is_closing = False

    @property
    @override
    def current_cover_position(self) -> int | None:
        """Return current position of cover (0=closed, 100=open)."""
        if (
            self._current_position_value is None
            or self._current_position_value.value is None
        ):
            # guard missing value
            return None
        return self.zwave_to_percent_position(self._current_position_value.value)

    async def _async_set_position_and_update_moving_state(
        self, target_position: int
    ) -> None:
        """Set the target position and update the moving state if applicable."""
        assert self._target_position_value
        result = await self._async_set_value(
            self._target_position_value, target_position
        )
        if (
            self._moving_state_disabled
            # If the command is unsupervised, or the device reported that it started
            # working, we can assume the cover is moving in the desired direction.
            or result is None
            or result.status
            not in (SetValueStatus.WORKING, SetValueStatus.SUCCESS_UNSUPERVISED)
            # If we don't know the current position, we don't know which direction
            # the cover is moving, so we can't update the moving state.
            or (current_value := self._current_position_value) is None
            or (current := current_value.value) is None
        ):
            return

        if target_position > current:
            self._attr_is_opening = True
            self._attr_is_closing = False
        elif target_position < current:
            self._attr_is_opening = False
            self._attr_is_closing = True
        else:
            return

        self.async_write_ha_state()

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        await self._async_set_position_and_update_moving_state(
            self.percent_to_zwave_position(kwargs[CoverServiceArgument.POSITION])
        )

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._async_set_position_and_update_moving_state(
            self._fully_open_position
        )

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        await self._async_set_position_and_update_moving_state(
            self._fully_closed_position
        )

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop cover."""
        assert self._stop_position_value
        # Stop the cover, will stop regardless of the actual direction of travel.
        result = await self._async_set_value(self._stop_position_value, False)
        # When stopping is successful (or unsupervised),
        # we can assume the cover has stopped moving.
        if result is not None and result.status in (
            SetValueStatus.SUCCESS,
            SetValueStatus.SUCCESS_UNSUPERVISED,
        ):
            self._attr_is_opening = False
            self._attr_is_closing = False
            self.async_write_ha_state()


class CoverTiltMixin(ZWaveBaseEntity, CoverEntity):
    """Mix-in class for cover with tilt support."""

    _current_tilt_value: ZwaveValue | None = None
    _target_tilt_value: ZwaveValue | None = None
    _stop_tilt_value: ZwaveValue | None = None

    def _set_tilt_values(
        self,
        current_value: ZwaveValue,
        target_value: ZwaveValue | None = None,
        stop_value: ZwaveValue | None = None,
    ) -> None:
        """Set values for tilt."""
        self._attr_supported_features = (
            (self._attr_supported_features or 0)
            | CoverEntityFeature.OPEN_TILT
            | CoverEntityFeature.CLOSE_TILT
            | CoverEntityFeature.SET_TILT_POSITION
        )
        self._current_tilt_value = current_value
        self._target_tilt_value = target_value or self.get_zwave_value(
            TARGET_VALUE_PROPERTY, value_property_key=current_value.property_key
        )

        if stop_value:
            self._stop_tilt_value = stop_value
            self._attr_supported_features |= CoverEntityFeature.STOP_TILT

    def percent_to_zwave_tilt(self, value: int) -> int:
        """Convert position in 0-100 scale to closed_value-open_value scale."""
        return (
            round(max(min(1, (value / 100)), 0) * self._tilt_range)
            + self._fully_closed_tilt
        )

    def zwave_to_percent_tilt(self, value: int) -> int:
        """Convert closed_value-open_value scale to position in 0-100 scale."""
        return round(((value - self._fully_closed_tilt) / self._tilt_range) * 100)

    @property
    def _fully_open_tilt(self) -> int:
        """Return value that represents fully opened tilt."""
        max_ = self.info.primary_value.metadata.max
        return 99 if max_ is None else int(max_)

    @property
    def _fully_closed_tilt(self) -> int:
        """Return value that represents fully closed tilt."""
        min_ = self.info.primary_value.metadata.min
        return 0 if min_ is None else int(min_)

    @property
    def _tilt_range(self) -> int:
        """Return range between fully opened and fully closed tilt."""
        return self._fully_open_tilt - self._fully_closed_tilt

    @property
    @override
    def current_cover_tilt_position(self) -> int | None:
        """Return current position of cover tilt.

        None is unknown, 0 is closed, 100 is fully open.
        """
        if (value := self._current_tilt_value) is None or value.value is None:
            return None
        return self.zwave_to_percent_tilt(int(value.value))

    @override
    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        assert self._target_tilt_value
        await self._async_set_value(
            self._target_tilt_value,
            self.percent_to_zwave_tilt(kwargs[CoverServiceArgument.TILT_POSITION]),
        )

    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        assert self._target_tilt_value
        await self._async_set_value(self._target_tilt_value, self._fully_open_tilt)

    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        assert self._target_tilt_value
        await self._async_set_value(self._target_tilt_value, self._fully_closed_tilt)

    @override
    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the cover tilt."""
        assert self._stop_tilt_value
        # Stop the tilt, will stop regardless of the actual direction of travel.
        await self._async_set_value(self._stop_tilt_value, False)


class ZWaveMultilevelSwitchCover(CoverPositionMixin):
    """Representation of a Z-Wave Cover that uses Multilevel Switch CC for position."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveCover entity."""
        super().__init__(config_entry, driver, info)
        self._set_position_values(
            self.info.primary_value,
            stop_value=(
                self.get_zwave_value(COVER_OPEN_PROPERTY)
                or self.get_zwave_value(COVER_UP_PROPERTY)
                or self.get_zwave_value(COVER_ON_PROPERTY)
            ),
        )

        # Multilevel Switch CC v3 and earlier don't report targetValue,
        # so we cannot determine when the cover stops moving,
        # especially when the device is controlled physically.
        # OPENING/CLOSING states must not be used for these devices,
        # because they will become stale/incorrect.
        if (
            self.info.primary_value.command_class == CommandClass.SWITCH_MULTILEVEL
            and self.info.primary_value.cc_version < 4
        ):
            self._moving_state_disabled = True


class ZWaveTiltCover(ZWaveMultilevelSwitchCover, CoverTiltMixin):
    """Representation of a Z-Wave cover device with tilt."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveCover entity."""
        super().__init__(config_entry, driver, info)

        template = cast(CoverTiltDataTemplate, self.info.platform_data_template)
        self._set_tilt_values(
            template.current_tilt_value(self.info.platform_data),
            template.target_tilt_value(self.info.platform_data),
        )


class ZWaveWindowCovering(CoverPositionMixin, CoverTiltMixin):
    """Representation of a Z-Wave Window Covering cover device."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize."""
        super().__init__(config_entry, driver, info)
        pos_value: ZwaveValue | None = None
        tilt_value: ZwaveValue | None = None
        self._up_value = cast(
            ZwaveValue,
            self.get_zwave_value(
                WINDOW_COVERING_LEVEL_CHANGE_UP_PROPERTY,
                value_property_key=info.primary_value.property_key,
            ),
        )
        self._down_value = cast(
            ZwaveValue,
            self.get_zwave_value(
                WINDOW_COVERING_LEVEL_CHANGE_DOWN_PROPERTY,
                value_property_key=info.primary_value.property_key,
            ),
        )

        # If primary value is for position, we have to search for a tilt value
        if info.primary_value.property_key in COVER_POSITION_PROPERTY_KEYS:
            pos_value = info.primary_value
            tilt_value = next(
                (
                    value
                    for property_key in COVER_TILT_PROPERTY_KEYS
                    if (
                        value := self.get_zwave_value(
                            CURRENT_VALUE_PROPERTY, value_property_key=property_key
                        )
                    )
                ),
                None,
            )
        # If primary value is for tilt, there is no position value
        else:
            tilt_value = info.primary_value

        # Set position and tilt values if they exist. If the corresponding value is of
        # the type No Position, we remove the corresponding set position feature.
        for set_values_func, value, set_position_feature in (
            (self._set_position_values, pos_value, CoverEntityFeature.SET_POSITION),
            (self._set_tilt_values, tilt_value, CoverEntityFeature.SET_TILT_POSITION),
        ):
            if value:
                set_values_func(
                    value,
                    stop_value=self.get_zwave_value(
                        WINDOW_COVERING_LEVEL_CHANGE_UP_PROPERTY,
                        value_property_key=value.property_key,
                    ),
                )
                if value.property_key in NO_POSITION_PROPERTY_KEYS:
                    assert self._attr_supported_features
                    self._attr_supported_features ^= set_position_feature

        # Slats without position support have a read-only target value and can
        # only be moved with level changes. Both ends of their range are closed,
        # so open tilt moves past the open angle and keeps going until stopped
        self._tilt_up_value: ZwaveValue | None = None
        self._tilt_down_value: ZwaveValue | None = None
        if tilt_value and tilt_value.property_key in NO_POSITION_PROPERTY_KEYS:
            self._tilt_up_value = self.get_zwave_value(
                WINDOW_COVERING_LEVEL_CHANGE_UP_PROPERTY,
                value_property_key=tilt_value.property_key,
            )
            self._tilt_down_value = self.get_zwave_value(
                WINDOW_COVERING_LEVEL_CHANGE_DOWN_PROPERTY,
                value_property_key=tilt_value.property_key,
            )

        additional_info: list[str] = [
            value.property_key_name.removesuffix(f" {NO_POSITION_SUFFIX}")
            for value in (self._current_position_value, self._current_tilt_value)
            if value and value.property_key_name
        ]
        self._attr_name = self.generate_name(additional_info=additional_info)
        if tilt_value:
            self._attr_device_class = CoverDeviceClass.BLIND
            self._attr_tilt_start_angle = -90
            self._attr_tilt_end_angle = 90
            # The open slat value 50 of the 0-99 scale reads back as 51
            self._attr_open_tilt_position = self.zwave_to_percent_tilt(SlatStates.OPEN)
        elif pos_value and pos_value.property_key in HORIZONTAL_POSITION_PROPERTY_KEYS:
            self._attr_device_class = CoverDeviceClass.CURTAIN
        else:
            self._attr_device_class = CoverDeviceClass.SHADE

    @property
    @override
    def _fully_open_tilt(self) -> int:
        """Return position to open cover tilt."""
        return SlatStates.OPEN

    @property
    @override
    def _fully_closed_tilt(self) -> int:
        """Return position to close cover tilt."""
        return SlatStates.CLOSED_1

    @property
    @override
    def _tilt_range(self) -> int:
        """Return range of valid tilt positions."""
        return abs(SlatStates.CLOSED_2 - SlatStates.CLOSED_1)

    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        if self._tilt_up_value is None:
            await super().async_open_cover_tilt(**kwargs)
            return
        await self._async_set_value(self._tilt_up_value, True)

    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        if self._tilt_down_value is None:
            await super().async_close_cover_tilt(**kwargs)
            return
        await self._async_set_value(self._tilt_down_value, True)

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        # Check before issuing the command in case targetValue report arrives early.
        already_open = (
            (cv := self._current_position_value) is not None
            and cv.value is not None
            and (tpv := self._target_position_value) is not None
            and tpv.value == cv.value == self._fully_open_position
        )
        result = await self._async_set_value(self._up_value, True)
        # StartLevelChange: SUCCESS means the device started
        # moving in the desired direction
        if (
            result is not None
            and result.status in SET_VALUE_SUCCESS
            and self.supported_features & CoverEntityFeature.SET_POSITION
            and not already_open
        ):
            self._attr_is_opening = True
            self._attr_is_closing = False
            self.async_write_ha_state()

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        # Check before issuing the command in case targetValue report arrives early.
        already_closed = (
            (cv := self._current_position_value) is not None
            and cv.value is not None
            and (tpv := self._target_position_value) is not None
            and tpv.value == cv.value == self._fully_closed_position
        )
        result = await self._async_set_value(self._down_value, True)
        # StartLevelChange: SUCCESS means the device started
        # moving in the desired direction
        if (
            result is not None
            and result.status in SET_VALUE_SUCCESS
            and self.supported_features & CoverEntityFeature.SET_POSITION
            and not already_closed
        ):
            self._attr_is_opening = False
            self._attr_is_closing = True
            self.async_write_ha_state()

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        result = await self._async_set_value(self._up_value, False)
        # When stopping is successful (or unsupervised),
        # we can assume the cover has stopped moving.
        if result is not None and result.status in (
            SetValueStatus.SUCCESS,
            SetValueStatus.SUCCESS_UNSUPERVISED,
        ):
            self._attr_is_opening = False
            self._attr_is_closing = False
            self.async_write_ha_state()


class ZwaveMotorizedBarrier(ZWaveBaseEntity, CoverEntity):
    """Representation of a Z-Wave motorized barrier device."""

    _attr_supported_features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
    _attr_device_class = CoverDeviceClass.GARAGE

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveMotorizedBarrier entity."""
        super().__init__(config_entry, driver, info)
        # TARGET_STATE_PROPERTY is required in the discovery schema.
        self._target_state = cast(
            ZwaveValue,
            self.get_zwave_value(TARGET_STATE_PROPERTY, add_to_watched_value_ids=False),
        )

    @property
    @override
    def is_opening(self) -> bool | None:
        """Return if the cover is opening or not."""
        if self.info.primary_value.value is None:
            return None
        return bool(self.info.primary_value.value == BarrierState.OPENING)

    @property
    @override
    def is_closing(self) -> bool | None:
        """Return if the cover is closing or not."""
        if self.info.primary_value.value is None:
            return None
        return bool(self.info.primary_value.value == BarrierState.CLOSING)

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed or not."""
        if self.info.primary_value.value is None:
            return None
        # If a barrier is in the stopped state, the only way to proceed is by
        # issuing an open cover command. Return None in this case which
        # produces an unknown state and allows it to be resolved with an open
        # command.
        if self.info.primary_value.value == BarrierState.STOPPED:
            return None

        return bool(self.info.primary_value.value == BarrierState.CLOSED)

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the garage door."""
        await self._async_set_value(self._target_state, BarrierState.OPEN)

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the garage door."""
        await self._async_set_value(self._target_state, BarrierState.CLOSED)


SHUTTER_ENTITY_DESCRIPTION = CoverEntityDescription(
    key="shutter", device_class=CoverDeviceClass.SHUTTER
)
SHUTTER_DISABLED_ENTITY_DESCRIPTION = CoverEntityDescription(
    key="shutter_disabled",
    device_class=CoverDeviceClass.SHUTTER,
    entity_registry_enabled_default=False,
)
BLIND_ENTITY_DESCRIPTION = CoverEntityDescription(
    key="blind", device_class=CoverDeviceClass.BLIND
)
GATE_ENTITY_DESCRIPTION = CoverEntityDescription(
    key="gate", device_class=CoverDeviceClass.GATE
)
SHADE_ENTITY_DESCRIPTION = CoverEntityDescription(
    key="shade", device_class=CoverDeviceClass.SHADE
)
WINDOW_ENTITY_DESCRIPTION = CoverEntityDescription(
    key="window", device_class=CoverDeviceClass.WINDOW
)

WINDOW_COVERING_COVER_CURRENT_VALUE_SCHEMA = ZWaveValueDiscoverySchema(
    command_class={CommandClass.WINDOW_COVERING},
    property={CURRENT_VALUE_PROPERTY},
    property_key=COVER_POSITION_PROPERTY_KEYS,
)

WINDOW_COVERING_SLAT_CURRENT_VALUE_SCHEMA = ZWaveValueDiscoverySchema(
    command_class={CommandClass.WINDOW_COVERING},
    property={CURRENT_VALUE_PROPERTY},
    property_key=COVER_TILT_PROPERTY_KEYS,
)

DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    # ====== START OF DEVICE SPECIFIC MAPPING SCHEMAS =======
    # Fibaro Shutter Fibaro FGR223
    # Combine both switch_multilevel endpoints into blind_tilt
    # if operating mode (151) is set to venetian blind (2)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0303},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SWITCH_MULTILEVEL},
            property={CURRENT_VALUE_PROPERTY},
            endpoint={1},
            type={ValueType.NUMBER},
        ),
        data_template=CoverTiltDataTemplate(
            current_tilt_value_id=ZwaveValueID(
                property_=CURRENT_VALUE_PROPERTY,
                command_class=CommandClass.SWITCH_MULTILEVEL,
                endpoint=2,
            ),
            target_tilt_value_id=ZwaveValueID(
                property_=TARGET_VALUE_PROPERTY,
                command_class=CommandClass.SWITCH_MULTILEVEL,
                endpoint=2,
            ),
        ),
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={151},
                endpoint={0},
                value={2},
            )
        ],
        entity_description=BLIND_ENTITY_DESCRIPTION,
        entity_class=ZWaveTiltCover,
    ),
    # Fibaro Shutter Fibaro FGR223
    # Suppress endpoint 2 (slat): it is either combined with endpoint 1 as blind_tilt
    # or has no practical function. The value is consumed to block fallthrough to a
    # generic cover schema, but no entity is created, so the entity description
    # and class are not used.
    # CC: Switch_Multilevel
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0303},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SWITCH_MULTILEVEL},
            property={CURRENT_VALUE_PROPERTY},
            endpoint={2},
            type={ValueType.NUMBER},
        ),
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
        discovery_suppressed=True,
    ),
    # Fibaro Shutter Fibaro FGR223
    # Operating mode (151) set to roller blind (1, 5, 6)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0303},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={151},
                endpoint={0},
                value={1, 5, 6},
            )
        ],
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Fibaro Shutter Fibaro FGR223
    # Operating mode (151) set to gate (3, 4)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0303},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={151},
                endpoint={0},
                value={3, 4},
            )
        ],
        entity_description=GATE_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Fibaro Nice BiDi-ZWave (IBT4ZWAVE)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0441},
        product_id={0x1000},
        product_type={0x2400},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        required_values=[SWITCH_MULTILEVEL_TARGET_VALUE_SCHEMA],
        entity_description=GATE_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Shelly Qubino Wave Shutter QNSH-001P10
    # Combine both switch_multilevel endpoints into blind_tilt
    # if operating mode (71) is set to venetian blind (1)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0460},
        product_id={0x0082, 0x0083, 0x0085},
        product_type={0x0003},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SWITCH_MULTILEVEL},
            property={CURRENT_VALUE_PROPERTY},
            endpoint={1},
            type={ValueType.NUMBER},
        ),
        data_template=CoverTiltDataTemplate(
            current_tilt_value_id=ZwaveValueID(
                property_=CURRENT_VALUE_PROPERTY,
                command_class=CommandClass.SWITCH_MULTILEVEL,
                endpoint=2,
            ),
            target_tilt_value_id=ZwaveValueID(
                property_=TARGET_VALUE_PROPERTY,
                command_class=CommandClass.SWITCH_MULTILEVEL,
                endpoint=2,
            ),
        ),
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={71},
                endpoint={0},
                value={1},
            )
        ],
        entity_description=BLIND_ENTITY_DESCRIPTION,
        entity_class=ZWaveTiltCover,
    ),
    # Shelly Qubino Wave Shutter QNSH-001P10
    # Suppress endpoint 2 (slat): it is either combined with endpoint 1 as blind_tilt
    # or has no practical function. The value is consumed to block fallthrough to a
    # generic cover schema, but no entity is created, so the entity description
    # and class are not used.
    # CC: Switch_Multilevel
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0460},
        product_id={0x0082, 0x0083, 0x0085},
        product_type={0x0003},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SWITCH_MULTILEVEL},
            property={CURRENT_VALUE_PROPERTY},
            endpoint={2},
            type={ValueType.NUMBER},
        ),
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
        discovery_suppressed=True,
    ),
    # Shelly Qubino Wave Shutter QNSH-001P10
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0460},
        product_id={0x0082, 0x0083, 0x0085},
        product_type={0x0003},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Fibaro Shutter Fibaro FGR222
    # Operating mode (10) set to roller blind (0, 1)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0301, 0x0302},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={10},
                endpoint={0},
                value={0, 1},
            )
        ],
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Fibaro Shutter Fibaro FGR222
    # Operating mode (10) set to gate (3, 4)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0301, 0x0302},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={10},
                endpoint={0},
                value={3, 4},
            )
        ],
        entity_description=GATE_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Fibaro Shutter Fibaro FGR222
    # Operating mode (10) set to venetian blind (2)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_id={0x1000, 0x1001},
        product_type={0x0301, 0x0302},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        data_template=CoverTiltDataTemplate(
            current_tilt_value_id=ZwaveValueID(
                property_="fibaro",
                command_class=CommandClass.MANUFACTURER_PROPRIETARY,
                endpoint=0,
                property_key="venetianBlindsTilt",
            ),
            target_tilt_value_id=ZwaveValueID(
                property_="fibaro",
                command_class=CommandClass.MANUFACTURER_PROPRIETARY,
                endpoint=0,
                property_key="venetianBlindsTilt",
            ),
        ),
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.MANUFACTURER_PROPRIETARY},
                property={"fibaro"},
                property_key={"venetianBlindsTilt"},
            ),
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={10},
                endpoint={0},
                value={2},
            ),
        ],
        entity_description=BLIND_ENTITY_DESCRIPTION,
        entity_class=ZWaveTiltCover,
    ),
    # Fibaro Shutter Fibaro FGR222
    # Operating mode (10) set to venetian blind (2)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x010F},
        product_type={0x0301, 0x0302},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.CONFIGURATION},
                property={10},
                endpoint={0},
                value={2},
            )
        ],
        entity_description=BLIND_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Aeotec Nano Shutter ZW141
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0371},
        product_id={0x008D},
        product_type={0x0003, 0x0103, 0x0203},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Qubino flush shutter
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0159},
        product_id={0x0052, 0x0053},
        product_type={0x0003},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Graber/Bali/Spring Fashion Covers
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x026E},
        product_id={0x5A31},
        product_type={0x4353},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=BLIND_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # iBlinds v2 window blind motor
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0287},
        product_id={0x000D},
        product_type={0x0003},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=BLIND_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Merten 507801 Connect Roller Shutter
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x007A},
        product_id={0x0001},
        product_type={0x8003},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SWITCH_MULTILEVEL},
            property={CURRENT_VALUE_PROPERTY},
            endpoint={0, 1},
            type={ValueType.NUMBER},
        ),
        assumed_state=True,
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Merten 507801 Connect Roller Shutter.
    # Disable endpoint 2, as it has no practical function. CC: Switch_Multilevel
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x007A},
        product_id={0x0001},
        product_type={0x8003},
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SWITCH_MULTILEVEL},
            property={CURRENT_VALUE_PROPERTY},
            endpoint={2},
            type={ValueType.NUMBER},
        ),
        assumed_state=True,
        entity_description=SHUTTER_DISABLED_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # ZVIDAR Z-CM-V01 (SmartWings/Deyi WM25L/V Z-Wave Motor for Roller Shade)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x045A},
        product_id={0x0507},
        product_type={0x0904},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=SHADE_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Simon IO: Roller Blind (700 Series)
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        manufacturer_id={0x0267},
        product_id={0x0000},
        product_type={0x0102},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=SHUTTER_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # ====== START OF GENERIC MAPPING SCHEMAS =======
    # Multilevel Switch CC
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        device_class_generic={"Multilevel Switch"},
        device_class_specific={
            "Motor Control Class A",
            "Motor Control Class B",
            "Motor Control Class C",
            "Multiposition Motor",
        },
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        absent_values=[
            WINDOW_COVERING_COVER_CURRENT_VALUE_SCHEMA,
            WINDOW_COVERING_SLAT_CURRENT_VALUE_SCHEMA,
        ],
        entity_description=WINDOW_ENTITY_DESCRIPTION,
        entity_class=ZWaveMultilevelSwitchCover,
    ),
    # Window Covering CC
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        primary_value=WINDOW_COVERING_COVER_CURRENT_VALUE_SCHEMA,
        entity_description=CoverEntityDescription(key="window_covering"),
        entity_class=ZWaveWindowCovering,
    ),
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        primary_value=WINDOW_COVERING_SLAT_CURRENT_VALUE_SCHEMA,
        absent_values=[WINDOW_COVERING_COVER_CURRENT_VALUE_SCHEMA],
        entity_description=CoverEntityDescription(key="window_covering_slat"),
        entity_class=ZWaveWindowCovering,
    ),
    # Barrier Operator CC
    NewZWaveDiscoverySchema(
        platform=Platform.COVER,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BARRIER_OPERATOR},
            property={CURRENT_STATE_PROPERTY},
            type={ValueType.NUMBER},
        ),
        required_values=[
            ZWaveValueDiscoverySchema(
                command_class={CommandClass.BARRIER_OPERATOR},
                property={TARGET_STATE_PROPERTY},
                type={ValueType.NUMBER},
            ),
        ],
        entity_description=CoverEntityDescription(key="motorized_barrier"),
        entity_class=ZwaveMotorizedBarrier,
    ),
]
