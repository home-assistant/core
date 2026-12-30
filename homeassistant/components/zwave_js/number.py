"""Support for Z-Wave controls using the number platform."""

from collections.abc import Mapping
from typing import Any, cast, override

from zwave_js_server.const import TARGET_VALUE_PROPERTY, CommandClass
from zwave_js_server.const.command_class.sound_switch import DEFAULT_VOLUME_PROPERTY
from zwave_js_server.const.command_class.wake_up import WAKE_UP_INTERVAL_PROPERTY
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.value import (
    AllowedRangeValue,
    AllowedSingleValue,
    AllowedValue,
    ConfigurationValue,
    ConfigurationValueType,
    Value,
)

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory, Platform, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    ATTR_RESERVED_VALUES,
    CONFIG_PARAMETER_WRITEABLE_VALUE_SCHEMA,
    DOMAIN,
    SIREN_TONE_SCHEMA,
    SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
)
from .entity import NewZwaveDiscoveryInfo, ZWaveBaseEntity
from .models import (
    NewZWaveDiscoverySchema,
    ValueType,
    ZwaveJSConfigEntry,
    ZWaveValueDiscoverySchema,
)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ZwaveJSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Z-Wave Number entity from Config Entry."""
    client = config_entry.runtime_data.client

    @callback
    def async_add_number(info: NewZwaveDiscoveryInfo) -> None:
        """Add Z-Wave number entity."""
        driver = client.driver
        assert driver is not None  # Driver is ready before platforms are loaded.
        async_add_entities([info.entity_class(config_entry, driver, info)])

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_{config_entry.entry_id}_add_{NUMBER_DOMAIN}",
            async_add_number,
        )
    )


class ZwaveNumberEntity(ZWaveBaseEntity, NumberEntity):
    """Representation of a Z-Wave number entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveNumberEntity entity."""
        super().__init__(config_entry, driver, info)
        self._target_value: Value | None
        if self.info.primary_value.metadata.writeable:
            self._target_value = self.info.primary_value
        else:
            self._target_value = self.get_zwave_value(TARGET_VALUE_PROPERTY)

        # Entity class attributes
        self._attr_name = self.generate_name(include_value_name=True)

    @property
    @override
    def native_min_value(self) -> float:
        """Return the minimum value."""
        min_ = self.info.primary_value.metadata.min
        return float(0 if min_ is None else min_)

    @property
    @override
    def native_max_value(self) -> float:
        """Return the maximum value."""
        max_ = self.info.primary_value.metadata.max
        return float(255 if max_ is None else max_)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the entity value."""
        value = self.info.primary_value.value
        return None if value is None else float(value)

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement of this entity, if any."""
        unit = self.info.primary_value.metadata.unit
        return None if unit is None else str(unit)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        if (target_value := self._target_value) is None:
            raise HomeAssistantError("Missing target value on device.")
        await self._async_set_value(target_value, value)


class ZWaveValveControlNumberEntity(ZwaveNumberEntity):
    """Representation of a Z-Wave thermostat valve control number."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveValveControlNumberEntity entity."""
        super().__init__(config_entry, driver, info)

        # Entity class attributes
        self._attr_name = self.generate_name(alternate_value_name="Valve control")


class ZWaveConfigParameterNumberEntity(ZwaveNumberEntity):
    """Representation of a Z-Wave config parameter number."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveConfigParameterNumber entity."""
        super().__init__(config_entry, driver, info)

        property_key_name = self.info.primary_value.property_key_name
        # Entity class attributes
        self._attr_name = self.generate_name(
            alternate_value_name=self.info.primary_value.property_name,
            additional_info=[property_key_name] if property_key_name else None,
        )

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return extra state attributes for entity."""
        if not self.info.primary_value.metadata.states:
            return None
        return {
            ATTR_RESERVED_VALUES: {
                int(k): v for k, v in self.info.primary_value.metadata.states.items()
            }
        }


class ZwaveVolumeNumberEntity(ZWaveBaseEntity, NumberEntity):
    """Representation of a volume number entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZwaveVolumeNumberEntity entity."""
        super().__init__(config_entry, driver, info)
        max_value = cast(int, self.info.primary_value.metadata.max)
        min_value = cast(int, self.info.primary_value.metadata.min)
        self.correction_factor = (max_value - min_value) or 1

        # Entity class attributes
        self._attr_native_min_value = 0
        self._attr_native_max_value = 1
        self._attr_native_step = 0.01
        self._attr_name = self.generate_name(include_value_name=True)

    @property
    @override
    def native_value(self) -> float | None:
        """Return the entity value."""
        if self.info.primary_value.value is None:
            return None
        return float(self.info.primary_value.value) / self.correction_factor

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        await self._async_set_value(
            self.info.primary_value, round(value * self.correction_factor)
        )


def _is_value_allowed(value: int, allowed: list[AllowedValue]) -> bool:
    """Return whether a value matches one of the allowed values or ranges."""
    for entry in allowed:
        if isinstance(entry, AllowedSingleValue):
            if value == entry.value:
                return True
        elif entry.from_ <= value <= entry.to and (
            (value - entry.from_) % (entry.step or 1) == 0
        ):
            return True
    return False


class ZWaveWakeUpIntervalNumberEntity(ZWaveBaseEntity, NumberEntity):
    """Representation of a Z-Wave Wake Up interval number entity."""

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: NewZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a ZWaveWakeUpIntervalNumberEntity entity."""
        super().__init__(config_entry, driver, info)
        # Use the translated name, the value metadata doesn't always have a label
        del self._attr_name

    @property
    @override
    def native_min_value(self) -> float:
        """Return the minimum value."""
        min_ = self.info.primary_value.metadata.min
        return float(0 if min_ is None else min_)

    @property
    @override
    def native_max_value(self) -> float:
        """Return the maximum value."""
        max_ = self.info.primary_value.metadata.max
        # Wake Up intervals are 24 bit
        return float(0xFFFFFF if max_ is None else max_)

    @property
    @override
    def native_step(self) -> float | None:
        """Return the step of the single allowed range, if there is one."""
        ranges = [
            entry
            for entry in self.info.primary_value.metadata.allowed or []
            if isinstance(entry, AllowedRangeValue)
        ]
        if len(ranges) == 1 and (step := ranges[0].step):
            return float(step)
        return None

    @property
    @override
    def native_value(self) -> float | None:
        """Return the entity value."""
        value = self.info.primary_value.value
        return None if value is None else float(value)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        # Converting from another unit can leave a whole number of seconds
        # slightly off, for example 1.1 h becomes 3960.0000000000005 s
        interval = round(value)
        allowed = self.info.primary_value.metadata.allowed
        if abs(value - interval) > 1e-6 or (
            allowed and not _is_value_allowed(interval, allowed)
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_wake_up_interval",
                translation_placeholders={"value": str(value)},
            )
        await self._async_set_value(self.info.primary_value, interval)


def _is_numeric_config_parameter(value: Value) -> bool:
    """Return if the Configuration CC value is a numeric parameter."""
    return cast(ConfigurationValue, value).configuration_value_type in (
        ConfigurationValueType.RANGE,
        ConfigurationValueType.MANUAL_ENTRY,
    )


DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    # Indicator CC (exclude property keys 3-5)
    NewZWaveDiscoverySchema(
        platform=Platform.NUMBER,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.INDICATOR},
            type={ValueType.NUMBER},
            not_property_key={3, 4, 5},
            readable=True,
            writeable=True,
        ),
        entity_description=NumberEntityDescription(
            key="indicator",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZwaveNumberEntity,
    ),
    # Sound Switch CC default volume
    NewZWaveDiscoverySchema(
        platform=Platform.NUMBER,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.SOUND_SWITCH},
            property={DEFAULT_VOLUME_PROPERTY},
            type={ValueType.NUMBER},
        ),
        required_values=[SIREN_TONE_SCHEMA],
        entity_description=NumberEntityDescription(key="default_volume"),
        entity_class=ZwaveVolumeNumberEntity,
    ),
    # Wake Up CC interval
    NewZWaveDiscoverySchema(
        platform=Platform.NUMBER,
        primary_value=ZWaveValueDiscoverySchema(
            command_class={CommandClass.WAKE_UP},
            property={WAKE_UP_INTERVAL_PROPERTY},
            type={ValueType.NUMBER},
        ),
        entity_description=NumberEntityDescription(
            key="wake_up_interval",
            translation_key="wake_up_interval",
            device_class=NumberDeviceClass.DURATION,
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
            mode=NumberMode.BOX,
            native_unit_of_measurement=UnitOfTime.SECONDS,
        ),
        entity_class=ZWaveWakeUpIntervalNumberEntity,
    ),
    # Configuration CC parameters
    NewZWaveDiscoverySchema(
        platform=Platform.NUMBER,
        primary_value=CONFIG_PARAMETER_WRITEABLE_VALUE_SCHEMA,
        primary_value_filter=_is_numeric_config_parameter,
        entity_description=NumberEntityDescription(
            key="config_parameter",
            entity_category=EntityCategory.CONFIG,
            entity_registry_enabled_default=False,
        ),
        entity_class=ZWaveConfigParameterNumberEntity,
    ),
]

# Tried after the schemas of all platforms.
GENERIC_DISCOVERY_SCHEMAS: list[NewZWaveDiscoverySchema] = [
    # Valve control for thermostats
    NewZWaveDiscoverySchema(
        platform=Platform.NUMBER,
        device_class_generic={"Thermostat"},
        primary_value=SWITCH_MULTILEVEL_CURRENT_VALUE_SCHEMA,
        entity_description=NumberEntityDescription(key="valve_control"),
        entity_class=ZWaveValveControlNumberEntity,
    ),
]
