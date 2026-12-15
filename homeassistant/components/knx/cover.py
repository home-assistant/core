"""Support for KNX cover entities."""

from collections.abc import Iterator
from contextlib import contextmanager
import time
from typing import Any, override

from xknx import XKNX
from xknx.devices import Cover as XknxCover
from xknx.telegram import Telegram

from homeassistant import config_entries
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverServiceArgument,
)
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers.entity import CONTEXT_RECENT_TIME_SECONDS
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType

from .const import CONF_SYNC_STATE, KNX_MODULE_KEY, CoverConf
from .entity import (
    KnxUiEntity,
    KnxUiEntityPlatformController,
    KnxYamlEntity,
    _KnxActorEntity,
    build_yaml_unique_id,
)
from .knx_module import KNXModule
from .schema import CoverSchema
from .storage.entity_store_schema import CoverKnxConfig, KnxEntityData
from .storage.knx_selector import state_and_passive, write_and_passive
from .telegrams import KnxTelegramContext


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the KNX cover platform."""
    knx_module = hass.data[KNX_MODULE_KEY]
    platform = async_get_current_platform()
    knx_module.config_store.add_platform(
        platform=Platform.COVER,
        controller=KnxUiEntityPlatformController(
            knx_module=knx_module,
            entity_platform=platform,
            entity_class=KnxUiCover,
        ),
    )

    entities: list[KnxYamlEntity | KnxUiEntity] = []
    if yaml_platform_config := knx_module.config_yaml.get(Platform.COVER):
        entities.extend(
            KnxYamlCover(knx_module, entity_config)
            for entity_config in yaml_platform_config
        )
    if ui_config := knx_module.config_store.get_entity_configs(
        Platform.COVER, CoverKnxConfig
    ):
        entities.extend(
            KnxUiCover(knx_module, unique_id, config)
            for unique_id, config in ui_config.items()
        )
    if entities:
        async_add_entities(entities)


class _KnxCover(CoverEntity, RestoreEntity, _KnxActorEntity):
    """Representation of a KNX cover."""

    _device: XknxCover
    _attr_open_tilt_position: int
    _attr_closed_tilt_positions: list[int]

    _travel_context: Context | None = None
    _travel_context_until: float = 0
    _travel_telegram: Telegram | None = None
    _in_travel_command = False
    _tilt_context: Context | None = None
    _tilt_context_until: float = 0

    def _is_tilt_update(self) -> bool:
        """Identify absolute angle updates using XKNX's configured addresses."""
        telegram = self._device.last_update.telegram
        return telegram is not None and any(
            telegram.destination_address == address
            for address in self._device.angle.group_addresses()
        )

    @override
    def _context_for_update(self, context: Context) -> Context:
        """Keep position and angle feedback tied to their respective commands."""
        update = self._device.last_update
        if not update.from_state_address:
            # Travel timer updates reuse the original telegram.
            if update.telegram is self._travel_telegram:
                return context
            return super()._context_for_update(context)
        if isinstance(context, KnxTelegramContext):
            if self._is_tilt_update():
                if (
                    self._tilt_context is not None
                    and time.time() <= self._tilt_context_until
                ):
                    return self._tilt_context
            elif (
                self._travel_context is not None
                and time.time() <= self._travel_context_until
            ):
                return self._travel_context
        return context

    @override
    def _remember_update_context(self, context: Context) -> None:
        """Retain separate causes and follow accepted position estimates."""
        if self._device.last_update.from_state_address:
            if not self._is_tilt_update() and context is self._travel_context:
                deadline = time.time() + self._device.remaining_travel_time() + 1
                self._travel_context_until = (
                    min(self._travel_context_until, deadline)
                    if not self._device.is_traveling()
                    else deadline
                )
            return
        tilt_update = self._is_tilt_update()
        telegram = self._device.last_update.telegram
        # Short/stop commands can stop both movement and tilt.
        stops_movement = telegram is not None and any(
            telegram.destination_address == address
            for value in (self._device.step, self._device.stop_)
            for address in value.group_addresses()
        )
        if tilt_update or stops_movement:
            self._tilt_context = context
            self._tilt_context_until = time.time() + CONTEXT_RECENT_TIME_SECONDS
        if tilt_update:
            return
        if (
            not self._in_travel_command
            and not stops_movement
            and telegram is self._travel_telegram
            and context is self._travel_context
        ):
            # A travel timer must not pick up a later tilt command's deadline.
            return
        self._travel_telegram = telegram
        service_until = (
            self._service_context_until if context is self._service_context else 0
        )
        self._travel_context = context
        self._travel_context_until = max(
            service_until, time.time() + self._device.remaining_travel_time() + 1
        )

    def init_base(self, open_tilt_position: int) -> None:
        """Initialize common attributes - may be based on xknx device instance."""
        self._attr_open_tilt_position = open_tilt_position
        # KNX slats are at their limits at 0% and 100%. If they are open in
        # between, they are closed at both ends.
        if open_tilt_position == 100:
            self._attr_closed_tilt_positions = [0]
        elif open_tilt_position == 0:
            self._attr_closed_tilt_positions = [100]
        else:
            self._attr_closed_tilt_positions = [0, 100]
        self._attr_supported_features = (
            CoverEntityFeature.CLOSE | CoverEntityFeature.OPEN
        )
        if self._device.supports_position or self._device.supports_stop:
            # when stop is supported, xknx travelcalculator can set position
            self._attr_supported_features |= CoverEntityFeature.SET_POSITION
        _supports_tilt = False
        if self._device.step.writable:
            _supports_tilt = True
            self._attr_supported_features |= (
                CoverEntityFeature.CLOSE_TILT
                | CoverEntityFeature.OPEN_TILT
                | CoverEntityFeature.STOP_TILT
            )
        if self._device.supports_angle:
            _supports_tilt = True
            self._attr_supported_features |= CoverEntityFeature.SET_TILT_POSITION
        if self._device.supports_stop:
            self._attr_supported_features |= CoverEntityFeature.STOP
            if _supports_tilt:
                self._attr_supported_features |= CoverEntityFeature.STOP_TILT

        self._attr_device_class = CoverDeviceClass.BLIND if _supports_tilt else None

    @override
    async def async_added_to_hass(self) -> None:
        """Restore last known position and tilt.

        For readable group addresses this bridges the gap until the bus read
        response arrives; for non-readable ones it is the only source of state.
        """
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is None or (
            last_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE)
        ):
            return
        if (
            position := last_state.attributes.get(
                CoverEntityStateAttribute.CURRENT_POSITION
            )
        ) is not None:
            # In KNX 0 is open, 100 is closed.
            self._device.travelcalculator.set_position(100 - position)
        if (
            tilt_position := last_state.attributes.get(
                CoverEntityStateAttribute.CURRENT_TILT_POSITION
            )
        ) is not None:
            self._device.angle.value = 100 - tilt_position

    @property
    @override
    def assumed_state(self) -> bool:
        """Return True if unable to access real state of the entity."""
        # Without a known position or movement value, the position is only
        # read from the restored state in the travelcalculator. This prevents
        # out-of-sync positions from disabling controls in the UI.
        return (
            self._device.position_current.value is None
            and self._device.position_target.value is None
            and self._device.updown.value is None
        )

    @property
    @override
    def current_cover_position(self) -> int | None:
        """Return the current position of the cover.

        None is unknown, 0 is closed, 100 is fully open.
        """
        # In KNX 0 is open, 100 is closed.
        if (pos := self._device.current_position()) is not None:
            return 100 - pos
        return None

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the cover is closed."""
        # state shall be "unknown" when xknx travelcalculator is not initialized
        if self._device.current_position() is None:
            return None
        return self._device.is_closed()

    @property
    @override
    def is_opening(self) -> bool:
        """Return if the cover is opening or not."""
        return self._device.is_opening()

    @property
    @override
    def is_closing(self) -> bool:
        """Return if the cover is closing or not."""
        return self._device.is_closing()

    @contextmanager
    def _travel_command(self) -> Iterator[None]:
        """XKNX can start a movement before processing its telegram."""
        with self._telegram_context():
            self._in_travel_command = True
            try:
                yield
            finally:
                self._in_travel_command = False

    @override
    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        with self._travel_command():
            await self._device.set_down()

    @override
    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        with self._travel_command():
            await self._device.set_up()

    @override
    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        with self._travel_command():
            knx_position = 100 - kwargs[CoverServiceArgument.POSITION]
            await self._device.set_position(knx_position)

    @override
    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        self._tilt_context = self._recent_service_context
        self._tilt_context_until = time.time() + CONTEXT_RECENT_TIME_SECONDS
        with self._travel_command():
            await self._device.stop()

    @property
    @override
    def current_cover_tilt_position(self) -> int | None:
        """Return current tilt position of cover."""
        if (angle := self._device.current_angle()) is not None:
            return 100 - angle
        return None

    @override
    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        """Move the cover tilt to a specific position."""
        with self._telegram_context():
            knx_tilt_position = 100 - kwargs[CoverServiceArgument.TILT_POSITION]
            await self._device.set_angle(knx_tilt_position)

    def _closed_tilt_target(self) -> int:
        """Return the closed tilt position to move the slats to."""
        if len(self._attr_closed_tilt_positions) == 1:
            return self._attr_closed_tilt_positions[0]
        # Closed at both ends: don't move the slats through the open position
        current = self.current_cover_tilt_position
        if current is not None and current > self._attr_open_tilt_position:
            return 100
        return 0

    @override
    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Open the cover tilt."""
        with self._telegram_context():
            if self._device.angle.writable:
                await self._device.set_angle(100 - self._attr_open_tilt_position)
            else:
                await self._device.set_short_up()

    @override
    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Close the cover tilt."""
        with self._telegram_context():
            if self._device.angle.writable:
                await self._device.set_angle(100 - self._closed_tilt_target())
            else:
                await self._device.set_short_down()

    @override
    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        """Stop the cover tilt."""
        await self.async_stop_cover(**kwargs)


class KnxYamlCover(_KnxCover, KnxYamlEntity):
    """Representation of a KNX cover configured from YAML."""

    _device: XknxCover

    def __init__(self, knx_module: KNXModule, config: ConfigType) -> None:
        """Initialize the cover."""
        self._device = XknxCover(
            xknx=knx_module.xknx,
            name=config[CONF_NAME],
            group_address_long=config.get(CoverSchema.CONF_MOVE_LONG_ADDRESS),
            group_address_short=config.get(CoverSchema.CONF_MOVE_SHORT_ADDRESS),
            group_address_stop=config.get(CoverSchema.CONF_STOP_ADDRESS),
            group_address_position_state=config.get(
                CoverSchema.CONF_POSITION_STATE_ADDRESS
            ),
            group_address_angle=config.get(CoverSchema.CONF_ANGLE_ADDRESS),
            group_address_angle_state=config.get(CoverSchema.CONF_ANGLE_STATE_ADDRESS),
            group_address_position=config.get(CoverSchema.CONF_POSITION_ADDRESS),
            travel_time_down=config[CoverConf.TRAVELLING_TIME_DOWN],
            travel_time_up=config[CoverConf.TRAVELLING_TIME_UP],
            invert_updown=config[CoverConf.INVERT_UPDOWN],
            invert_position=config[CoverConf.INVERT_POSITION],
            invert_angle=config[CoverConf.INVERT_ANGLE],
            sync_state=config[CONF_SYNC_STATE],
        )
        super().__init__(
            knx_module=knx_module,
            unique_id=build_yaml_unique_id(
                self._device.updown.group_address,
                self._device.position_target.group_address,
            ),
            entity_config=config,
        )
        self.init_base(config[CoverConf.OPEN_TILT_POSITION])
        if custom_device_class := config.get(CONF_DEVICE_CLASS):
            self._attr_device_class = custom_device_class


def _create_ui_cover(xknx: XKNX, conf: CoverKnxConfig, name: str | None) -> XknxCover:
    """Return a KNX Cover device to be used within XKNX."""
    return XknxCover(
        xknx=xknx,
        name=name,
        group_address_long=write_and_passive(conf.ga_up_down),
        group_address_short=write_and_passive(conf.ga_step),
        group_address_stop=write_and_passive(conf.ga_stop),
        group_address_position=write_and_passive(conf.ga_position_set),
        group_address_position_state=state_and_passive(conf.ga_position_state),
        group_address_angle=conf.ga_angle.write if conf.ga_angle else None,
        group_address_angle_state=state_and_passive(conf.ga_angle),
        travel_time_down=conf.travelling_time_down,
        travel_time_up=conf.travelling_time_up,
        invert_updown=conf.invert_updown,
        invert_position=conf.invert_position,
        invert_angle=conf.invert_angle,
        sync_state=conf.sync_state,
    )


class KnxUiCover(_KnxCover, KnxUiEntity):
    """Representation of a KNX cover configured from the UI."""

    _device: XknxCover

    def __init__(
        self,
        knx_module: KNXModule,
        unique_id: str,
        config: KnxEntityData[CoverKnxConfig],
    ) -> None:
        """Initialize KNX cover."""
        super().__init__(
            knx_module=knx_module,
            unique_id=unique_id,
            entity_config=config.entity,
        )
        self._device = _create_ui_cover(knx_module.xknx, config.knx, config.entity.name)
        self.init_base(config.knx.open_tilt_position)
