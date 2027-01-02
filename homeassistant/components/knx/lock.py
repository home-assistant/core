"""Support for KNX switch entities."""

from typing import Any, override

from xknx.devices import Switch as XknxSwitch

from homeassistant import config_entries
from homeassistant.components.lock import LockEntity, LockState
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

from .const import CONF_RESPOND_TO_READ, CONF_SYNC_STATE, KNX_ADDRESS, KNX_MODULE_KEY
from .entity import (
    KnxUiEntity,
    KnxUiEntityPlatformController,
    KnxYamlEntity,
    build_yaml_unique_id,
)
from .knx_module import KNXModule
from .schema import LockSchema
from .storage.entity_store_schema import KnxEntityData, LockKnxConfig
from .storage.knx_selector import state_and_passive


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up lock(s) for KNX platform."""
    knx_module = hass.data[KNX_MODULE_KEY]
    platform = async_get_current_platform()
    knx_module.config_store.add_platform(
        platform=Platform.LOCK,
        controller=KnxUiEntityPlatformController(
            knx_module=knx_module,
            entity_platform=platform,
            entity_class=KnxUiLock,
        ),
    )

    entities: list[KnxYamlEntity | KnxUiEntity] = []
    if yaml_platform_config := knx_module.config_yaml.get(Platform.LOCK):
        entities.extend(
            KnxYamlLock(knx_module, entity_config)
            for entity_config in yaml_platform_config
        )
    if ui_config := knx_module.config_store.get_entity_configs(
        Platform.LOCK, LockKnxConfig
    ):
        entities.extend(
            KnxUiLock(knx_module, unique_id, config)
            for unique_id, config in ui_config.items()
        )
    if entities:
        async_add_entities(entities)


class _KnxLock(LockEntity, RestoreEntity):
    """Base class for a KNX lock."""

    _device: XknxSwitch

    @override
    async def async_added_to_hass(self) -> None:
        """Restore last state."""
        await super().async_added_to_hass()
        if last_state := await self.async_get_last_state():
            if last_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                self._device.switch.value = last_state.state == LockState.LOCKED

    @property
    @override
    def is_locked(self) -> bool | None:
        """Return true if device is locked."""
        return self._device.state

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Locks the device."""
        await self._device.set_on()

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlocks the device."""
        await self._device.set_off()


class KnxYamlLock(_KnxLock, KnxYamlEntity):
    """Representation of a KNX lock configured from YAML."""

    _device: XknxSwitch

    def __init__(self, knx_module: KNXModule, config: ConfigType) -> None:
        """Initialize of KNX switch."""
        self._device = XknxSwitch(
            xknx=knx_module.xknx,
            name=config[CONF_NAME],
            group_address=config[KNX_ADDRESS],
            group_address_state=config.get(LockSchema.CONF_STATE_ADDRESS),
            respond_to_read=config[CONF_RESPOND_TO_READ],
            sync_state=config[CONF_SYNC_STATE],
            invert=config[LockSchema.CONF_INVERT],
        )
        super().__init__(
            knx_module=knx_module,
            unique_id=build_yaml_unique_id(self._device.switch.group_address),
            entity_config=config,
        )
        self._attr_device_class = config.get(CONF_DEVICE_CLASS)


class KnxUiLock(_KnxLock, KnxUiEntity):
    """Representation of a KNX lock configured from UI."""

    _device: XknxSwitch

    def __init__(
        self,
        knx_module: KNXModule,
        unique_id: str,
        config: KnxEntityData[LockKnxConfig],
    ) -> None:
        """Initialize KNX switch."""
        super().__init__(
            knx_module=knx_module,
            unique_id=unique_id,
            entity_config=config.entity,
        )
        knx_conf = config.knx
        self._device = XknxSwitch(
            knx_module.xknx,
            name=config.entity.name,
            group_address=knx_conf.ga_lock.write,
            group_address_state=state_and_passive(knx_conf.ga_lock),
            respond_to_read=knx_conf.respond_to_read,
            sync_state=knx_conf.sync_state,
            invert=knx_conf.invert,
        )
