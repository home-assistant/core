"""Support for KNX valve entities."""

from typing import Any, override

from xknx import XKNX
from xknx.devices import Cover as XknxCover

from homeassistant import config_entries
from homeassistant.components.valve import (
    ValveEntity,
    ValveEntityFeature,
    ValveEntityStateAttribute,
)
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType

from .const import CONF_SYNC_STATE, KNX_MODULE_KEY, ValveConf
from .entity import (
    KnxUiEntity,
    KnxUiEntityPlatformController,
    KnxYamlEntity,
    build_yaml_unique_id,
)
from .knx_module import KNXModule
from .schema import ValveSchema
from .storage.entity_store_schema import KnxEntityData, ValveKnxConfig
from .storage.knx_selector import state_and_passive, write_and_passive


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the KNX valve platform."""
    knx_module = hass.data[KNX_MODULE_KEY]
    platform = async_get_current_platform()
    knx_module.config_store.add_platform(
        platform=Platform.VALVE,
        controller=KnxUiEntityPlatformController(
            knx_module=knx_module,
            entity_platform=platform,
            entity_class=KnxUiValve,
        ),
    )

    entities: list[KnxYamlEntity | KnxUiEntity] = []
    if yaml_platform_config := knx_module.config_yaml.get(Platform.VALVE):
        entities.extend(
            KnxYamlValve(knx_module, entity_config)
            for entity_config in yaml_platform_config
        )
    if ui_config := knx_module.config_store.get_entity_configs(
        Platform.VALVE, ValveKnxConfig
    ):
        entities.extend(
            KnxUiValve(knx_module, unique_id, config)
            for unique_id, config in ui_config.items()
        )
    if entities:
        async_add_entities(entities)


class _KnxValve(ValveEntity, RestoreEntity):
    """Representation of a KNX valve."""

    _device: XknxCover

    def init_base(self) -> None:
        """Initialize common attributes - may be based on xknx device instance."""
        self._attr_supported_features = (
            ValveEntityFeature.CLOSE | ValveEntityFeature.OPEN
        )
        if self._device.supports_position or self._device.supports_stop:
            # when stop is supported, xknx travelcalculator can set position
            self._attr_supported_features |= ValveEntityFeature.SET_POSITION

        self._attr_reports_position = self._device.supports_position

        if self._device.supports_stop:
            self._attr_supported_features |= ValveEntityFeature.STOP

    @override
    async def async_added_to_hass(self) -> None:
        """Restore last known position.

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
                ValveEntityStateAttribute.CURRENT_POSITION
            )
        ) is not None:
            # In KNX 0 is open, 100 is closed.
            self._device.travelcalculator.set_position(100 - position)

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
    def current_valve_position(self) -> int | None:
        """Return the current position of the valve.

        None is unknown, 0 is closed, 100 is fully open.
        """
        # In KNX 0 is open, 100 is closed.
        if (pos := self._device.current_position()) is not None:
            return 100 - pos
        return None

    @property
    @override
    def is_closed(self) -> bool | None:
        """Return if the valve is closed."""
        # state shall be "unknown" when xknx travelcalculator is not initialized
        if self._device.current_position() is None:
            return None
        return self._device.is_closed()

    @property
    @override
    def is_opening(self) -> bool:
        """Return if the valve is opening or not."""
        return self._device.is_opening()

    @property
    @override
    def is_closing(self) -> bool:
        """Return if the valve is closing or not."""
        return self._device.is_closing()

    @override
    async def async_close_valve(self, **kwargs: Any) -> None:
        """Close the valve."""
        await self._device.set_down()

    @override
    async def async_open_valve(self, **kwargs: Any) -> None:
        """Open the valve."""
        await self._device.set_up()

    @override
    async def async_set_valve_position(self, position: int) -> None:
        """Move the valve to a specific position."""
        knx_position = 100 - position
        await self._device.set_position(knx_position)

    @override
    async def async_stop_valve(self, **kwargs: Any) -> None:
        """Stop the valve."""
        await self._device.stop()


class KnxYamlValve(_KnxValve, KnxYamlEntity):
    """Representation of a KNX valve configured from YAML."""

    _device: XknxCover

    def __init__(self, knx_module: KNXModule, config: ConfigType) -> None:
        """Initialize the valve."""
        self._device = XknxCover(
            xknx=knx_module.xknx,
            name=config[CONF_NAME],
            group_address_long=config.get(ValveSchema.CONF_MOVE_LONG_ADDRESS),
            group_address_short=config.get(ValveSchema.CONF_MOVE_SHORT_ADDRESS),
            group_address_stop=config.get(ValveSchema.CONF_STOP_ADDRESS),
            group_address_position_state=config.get(
                ValveSchema.CONF_POSITION_STATE_ADDRESS
            ),
            group_address_position=config.get(ValveSchema.CONF_POSITION_ADDRESS),
            travel_time_down=config[ValveConf.TRAVELLING_TIME_CLOSE],
            travel_time_up=config[ValveConf.TRAVELLING_TIME_OPEN],
            invert_updown=config[ValveConf.INVERT_OPEN_CLOSE],
            invert_position=config[ValveConf.INVERT_POSITION],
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
        self.init_base()
        if custom_device_class := config.get(CONF_DEVICE_CLASS):
            self._attr_device_class = custom_device_class


def _create_ui_valve(xknx: XKNX, conf: ValveKnxConfig, name: str | None) -> XknxCover:
    """Return a KNX Cover device to be used within XKNX."""
    return XknxCover(
        xknx=xknx,
        name=name,
        group_address_long=write_and_passive(conf.ga_open_close),
        group_address_short=write_and_passive(conf.ga_step),
        group_address_stop=write_and_passive(conf.ga_stop),
        group_address_position=write_and_passive(conf.ga_position_set),
        group_address_position_state=state_and_passive(conf.ga_position_state),
        travel_time_down=conf.travelling_time_close,
        travel_time_up=conf.travelling_time_open,
        invert_updown=conf.invert_open_close,
        invert_position=conf.invert_position,
        sync_state=conf.sync_state,
    )


class KnxUiValve(_KnxValve, KnxUiEntity):
    """Representation of a KNX valve configured from the UI."""

    _device: XknxCover

    def __init__(
        self,
        knx_module: KNXModule,
        unique_id: str,
        config: KnxEntityData[ValveKnxConfig],
    ) -> None:
        """Initialize KNX valve."""
        super().__init__(
            knx_module=knx_module,
            unique_id=unique_id,
            entity_config=config.entity,
        )
        self._device = _create_ui_valve(knx_module.xknx, config.knx, config.entity.name)
        self.init_base()
