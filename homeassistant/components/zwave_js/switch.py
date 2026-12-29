"""Representation of Z-Wave switches."""

from dataclasses import dataclass
from typing import Any, cast, override

from zwave_js_server.const import TARGET_VALUE_PROPERTY, CommandClass
from zwave_js_server.const.command_class.barrier_operator import (
    SIGNALING_STATE_PROPERTY,
    BarrierEventSignalingSubsystemState,
)
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.value import (
    ConfigurationValue,
    ConfigurationValueType,
    Value as ZwaveValue,
)

from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import STATE_ON, EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    COLOR_SWITCH_CURRENT_VALUE_SCHEMA,
    CONFIG_PARAMETER_WRITEABLE_VALUE_SCHEMA,
    DOMAIN,
    SWITCH_BINARY_CURRENT_VALUE_SCHEMA,
    SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
)
from .entity import (
    ZWaveBaseEntity,
    ZwaveDiscoveryInfo,
    ZWaveEntityDescription,
    ZWaveNameSource,
    ZWaveNodeBaseEntity,
    ZWaveNodeDiscoveryInfo,
)
from .helpers import is_controller_firmware_update_supported
from .models import (
    ValueType,
    ZWaveDiscoverySchema,
    ZwaveJSConfigEntry,
    ZWaveNodeDiscoverySchema,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ZWaveSwitchEntityDescription(SwitchEntityDescription, ZWaveEntityDescription):
    """Describe a Z-Wave switch entity."""


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave sensor from config entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_switch(info: ZwaveDiscoveryInfo) -> None:
        """Add Z-Wave Switch."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        async_add_entities([info.entity_class(config_entry, driver, info)])

    @callback
    def async_add_node_switch(info: ZWaveNodeDiscoveryInfo) -> None:
        """Add Z-Wave node switch."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        async_add_entities([info.entity_class(config_entry, driver, info)])

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{SWITCH_DOMAIN}",
            async_add_switch,
        )
    )

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_node_{SWITCH_DOMAIN}",
            async_add_node_switch,
        )
    )


class ZWaveSwitch(ZWaveBaseEntity, SwitchEntity):
    """Representation of a Z-Wave switch."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize the switch."""
        super().__init__(config_entry, driver, info)

        self._target_value = self.get_zwave_value(TARGET_VALUE_PROPERTY)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return a boolean for the state of the switch."""
        if self.info.primary_value.value is None:
            # guard missing value
            return None
        return bool(self.info.primary_value.value)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        if self._target_value is not None:
            await self._async_set_value(self._target_value, True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        if self._target_value is not None:
            await self._async_set_value(self._target_value, False)


class ZWaveIndicatorSwitch(ZWaveSwitch):
    """Representation of a Z-Wave Indicator CC switch."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize the switch."""
        super().__init__(config_entry, driver, info)
        self._target_value = self.info.primary_value


class ZWaveBarrierEventSignalingSwitch(ZWaveBaseEntity, SwitchEntity):
    """Switch is used to turn on/off a barrier device's event signaling subsystem."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveBarrierEventSignalingSwitch entity."""
        super().__init__(config_entry, driver, info)
        self._state: bool | None = None

        self._update_state()

    @callback
    @override
    def on_value_update(self) -> None:
        """Call when a watched value is added or updated."""
        self._update_state()

    @property
    @override
    def is_on(self) -> bool | None:
        """Return a boolean for the state of the switch."""
        return self._state

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_set_value(
            self.info.primary_value, BarrierEventSignalingSubsystemState.ON
        )
        # this value is not refreshed, so assume success
        self._state = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_set_value(
            self.info.primary_value, BarrierEventSignalingSubsystemState.OFF
        )
        # this value is not refreshed, so assume success
        self._state = False
        self.async_write_ha_state()

    @callback
    def _update_state(self) -> None:
        self._state = None
        if self.info.primary_value.value is not None:
            self._state = (
                self.info.primary_value.value == BarrierEventSignalingSubsystemState.ON
            )


class ZWaveConfigParameterSwitch(ZWaveSwitch):
    """Representation of a Z-Wave config parameter switch."""

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_set_value(self.info.primary_value, 1)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_set_value(self.info.primary_value, 0)


class ZWaveBetaFirmwareSwitch(ZWaveNodeBaseEntity, SwitchEntity, RestoreEntity):
    """Switch to include beta firmware in the node's firmware updates."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "beta_firmware"
    _remove_on_reinterview = True

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZWaveNodeDiscoveryInfo,
    ) -> None:
        """Initialize the beta firmware switch."""
        super().__init__(config_entry, driver, info)
        self._beta_firmware_node_ids = config_entry.runtime_data.beta_firmware_node_ids
        self._attr_is_on = False

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last state."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_is_on = last_state.state == STATE_ON
        if self._attr_is_on:
            self._beta_firmware_node_ids.add(self.node.node_id)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Stop offering beta firmware for the node."""
        await super().async_will_remove_from_hass()
        self._beta_firmware_node_ids.discard(self.node.node_id)
        # A disabled switch leaves the update entity behind
        if self._attr_is_on and self.registry_entry and self.registry_entry.disabled:
            self._async_notify_update_entity()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Include beta firmware in firmware updates."""
        self._beta_firmware_node_ids.add(self.node.node_id)
        self._attr_is_on = True
        self.async_write_ha_state()
        self._async_notify_update_entity()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Exclude beta firmware from firmware updates."""
        self._beta_firmware_node_ids.discard(self.node.node_id)
        self._attr_is_on = False
        self.async_write_ha_state()
        self._async_notify_update_entity()

    @callback
    def _async_notify_update_entity(self) -> None:
        """Make the update entity check for firmware updates again."""
        async_dispatcher_send(
            self.hass, f"{DOMAIN}_{self._base_unique_id}_beta_firmware_changed"
        )


def _is_boolean_config_parameter(value: ZwaveValue) -> bool:
    """Return if the Configuration CC value is a boolean parameter."""
    return (
        cast(ConfigurationValue, value).configuration_value_type
        == ConfigurationValueType.BOOLEAN
    )


BINARY_SWITCH_ENTITY_DESCRIPTION = SwitchEntityDescription(key="binary_switch")

DISCOVERY_SCHEMAS: list[ZWaveDiscoverySchema] = [
    # Vision Security ZL7432 In Wall Dual Relay Switch
    # Must come before the generic Binary Switch CC schemas.
    ZWaveDiscoverySchema(
        platform=Platform.SWITCH,
        manufacturer_id={0x0109},
        product_id={0x1711, 0x1717},
        product_type={0x2017},
        primary_value=SWITCH_BINARY_CURRENT_VALUE_SCHEMA,
        assumed_state=True,
        entity_description=BINARY_SWITCH_ENTITY_DESCRIPTION,
        entity_class=ZWaveSwitch,
    ),
    # Binary Switch CC when Multilevel Switch and Color Switch CC exist ->
    # On/Off switch, assign color to light entity instead
    ZWaveDiscoverySchema(
        platform=Platform.SWITCH,
        primary_value=SWITCH_BINARY_CURRENT_VALUE_SCHEMA,
        required_values=[
            SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
            COLOR_SWITCH_CURRENT_VALUE_SCHEMA,
        ],
        entity_description=BINARY_SWITCH_ENTITY_DESCRIPTION,
        entity_class=ZWaveSwitch,
    ),
    # Binary Switch CC without Color Switch CC -> On/Off switch
    ZWaveDiscoverySchema(
        platform=Platform.SWITCH,
        primary_value=SWITCH_BINARY_CURRENT_VALUE_SCHEMA,
        absent_values=[COLOR_SWITCH_CURRENT_VALUE_SCHEMA],
        entity_description=BINARY_SWITCH_ENTITY_DESCRIPTION,
        entity_class=ZWaveSwitch,
    ),
    # Indicator CC
    ZWaveDiscoverySchema(
        platform=Platform.SWITCH,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.INDICATOR},
            type={ValueType.BOOLEAN},
            readable=True,
            writeable=True,
        ),
        entity_description=ZWaveSwitchEntityDescription(
            key="indicator",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
            name_source=ZWaveNameSource.VALUE_LABEL,
        ),
        entity_class=ZWaveIndicatorSwitch,
    ),
    # Barrier Operator CC signaling states
    ZWaveDiscoverySchema(
        platform=Platform.SWITCH,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.BARRIER_OPERATOR},
            property={SIGNALING_STATE_PROPERTY},
            type={ValueType.NUMBER},
        ),
        entity_description=ZWaveSwitchEntityDescription(
            key="barrier_event_signaling_state",
            name_source=ZWaveNameSource.VALUE_LABEL,
        ),
        entity_class=ZWaveBarrierEventSignalingSwitch,
    ),
    # Configuration CC parameters
    ZWaveDiscoverySchema(
        platform=Platform.SWITCH,
        primary_value=CONFIG_PARAMETER_WRITEABLE_VALUE_SCHEMA,
        primary_value_filter=_is_boolean_config_parameter,
        entity_description=ZWaveSwitchEntityDescription(
            key="config_parameter",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
            name_source=ZWaveNameSource.PROPERTY,
        ),
        entity_class=ZWaveConfigParameterSwitch,
    ),
]

# The node conditions must agree with the firmware update schemas in update.py.
NODE_DISCOVERY_SCHEMAS: list[ZWaveNodeDiscoverySchema] = [
    ZWaveNodeDiscoverySchema(
        platform=Platform.SWITCH,
        entity_class=ZWaveBetaFirmwareSwitch,
        unique_id_suffix="beta_firmware",
        is_controller_node=True,
        node_filter=is_controller_firmware_update_supported,
        discover_on_ready=True,
    ),
    ZWaveNodeDiscoverySchema(
        platform=Platform.SWITCH,
        entity_class=ZWaveBetaFirmwareSwitch,
        unique_id_suffix="beta_firmware",
        is_controller_node=False,
        command_class={CommandClass.FIRMWARE_UPDATE_MD},
        discover_on_ready=True,
    ),
]
