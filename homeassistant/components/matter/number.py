"""Matter Number Inputs."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, override

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor, ClusterCommand
from matter_server.client.models import device_types
from matter_server.client.models.node import MatterEndpoint
from matter_server.common import custom_clusters

from homeassistant.components.light import DEFAULT_MAX_KELVIN
from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    EntityCategory,
    Platform,
    UnitOfElectricCurrent,
    UnitOfLength,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import color as color_util

from .const import DOMAIN, MATTER_MAX_MIREDS, ZIMI_SWITCH_PRODUCT_IDS, ZIMI_VENDOR_ID
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry, write_error_status
from .models import MatterDiscoverySchema

# Thermostat ClusterRevision (Matter spec 7.13.1) at which the
# LocalTemperatureCalibration range was extended from ±2.5°C to the full
# int8 storage range of ±12.7°C (Matter 1.4, see connectedhomeip
# data_model/1.4/clusters/Thermostat.xml vs. data_model/1.3/clusters/Thermostat.xml)
THERMOSTAT_EXTENDED_CALIBRATION_REVISION = 7

# Matter SDK default of the Thermostat MinSetpointDeadBand attribute, in 0.1 °C
DEFAULT_MIN_SETPOINT_DEAD_BAND = 25


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter Number Input from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.NUMBER, async_add_entities)


def _startup_mireds_to_kelvin(value: int | None) -> int:
    """Convert StartUpColorTemperatureMireds to Kelvin, 0 meaning previous."""
    # Treat values outside the spec range (such as 0 or 0xFFFF) as null
    if value is None or not 0 < value <= MATTER_MAX_MIREDS:
        return 0
    return color_util.color_temperature_mired_to_kelvin(value)


def _kelvin_to_startup_mireds(value: float) -> int | None:
    """Convert Kelvin to StartUpColorTemperatureMireds, 0 meaning previous."""
    if value == 0:
        return None
    return min(color_util.color_temperature_kelvin_to_mired(value), MATTER_MAX_MIREDS)


def _physical_min_mireds_to_max_kelvin(value: float) -> float:
    """Convert ColorTempPhysicalMinMireds to the maximum Kelvin value."""
    # Avoid dividing by zero when the device reports 0
    if not value:
        return DEFAULT_MAX_KELVIN
    return color_util.color_temperature_mired_to_kelvin(value)


@dataclass(frozen=True, kw_only=True)
class MatterNumberEntityDescription(NumberEntityDescription, MatterEntityDescription):
    """Describe Matter Number Input entities."""


@dataclass(frozen=True, kw_only=True)
class MatterRangeNumberEntityDescription(
    NumberEntityDescription, MatterEntityDescription
):
    """Describe Matter Number Input entities with min and max values."""

    ha_to_device: Callable[[Any], Any] = lambda x: x

    # attribute descriptors to get the min and max value
    min_attribute: type[ClusterAttributeDescriptor] | None = None
    max_attribute: type[ClusterAttributeDescriptor] | None = None
    step_attribute: type[ClusterAttributeDescriptor] | None = None

    # Functions to format the min, max and step values for display or conversion
    format_min_value: Callable[[float], float] = lambda x: x
    format_max_value: Callable[[float], float] = lambda x: x
    format_step_value: Callable[[float], float] = lambda x: x

    # command: a custom callback to create the command to send to the device
    # the callback's argument will be the converted device value from ha_to_device
    # if omitted the command will just be a write_attribute
    # command to the primary attribute
    command: Callable[[int], ClusterCommand] | None = None


class MatterNumber(MatterEntity, NumberEntity):
    """Representation of a Matter Attribute as a Number entity."""

    entity_description: MatterNumberEntityDescription

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        sendvalue = int(value)
        if value_convert := self.entity_description.ha_to_device:
            sendvalue = value_convert(value)
        await self.write_attribute(value=sendvalue)

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        if value_convert := self.entity_description.device_to_ha:
            value = value_convert(value)
        self._attr_native_value = value


class MatterRangeNumber(MatterEntity, NumberEntity):
    """Matter Attribute as a Number entity with min and max."""

    entity_description: MatterRangeNumberEntityDescription

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        send_value = self.entity_description.ha_to_device(value)
        if self.entity_description.command:
            # custom command defined to set the new value
            await self.send_device_command(
                self.entity_description.command(send_value),
            )
            return
        # regular write attribute to set the new value
        await self.write_attribute(
            value=send_value,
        )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        # get the value from the primary attribute and convert
        # it to the HA value if needed
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        if value is not None and (
            value_convert := self.entity_description.device_to_ha
        ):
            value = value_convert(value)
        self._attr_native_value = value

        # min case 1: get min from the attribute and convert it
        if self.entity_description.min_attribute:
            min_value = self.get_matter_attribute_value(
                self.entity_description.min_attribute
            )
            if min_value is not None:
                min_convert = self.entity_description.format_min_value
                self._attr_native_min_value = min_convert(min_value)
        # min case 2: get the min from entity_description
        elif self.entity_description.native_min_value is not None:
            self._attr_native_min_value = self.entity_description.native_min_value

        # max case 1: get max from the attribute and convert it
        if self.entity_description.max_attribute:
            max_value = self.get_matter_attribute_value(
                self.entity_description.max_attribute
            )
            if max_value is not None:
                max_convert = self.entity_description.format_max_value
                self._attr_native_max_value = max_convert(max_value)
        # max case 2: get the max from entity_description
        elif self.entity_description.native_max_value is not None:
            self._attr_native_max_value = self.entity_description.native_max_value

        # an inverted range would reject every value
        self._attr_native_min_value = min(self.native_min_value, self.native_max_value)

        # step is optional on the cluster, the NumberEntity default of 1 applies otherwise
        if self.entity_description.step_attribute:
            step_value = self.get_matter_attribute_value(
                self.entity_description.step_attribute
            )
            # Step is 1 to (Max - Min) per spec, ignore out-of-range values such as 0
            if step_value and step_value > 0:
                step_convert = self.entity_description.format_step_value
                self._attr_native_step = step_convert(step_value)


@dataclass(frozen=True, kw_only=True)
class MatterThermostatSetpointNumberEntityDescription(
    MatterRangeNumberEntityDescription
):
    """Describe a Thermostat setpoint with the cluster's layered limits."""

    # Used when min_attribute/max_attribute isn't reported
    abs_min_attribute: type[ClusterAttributeDescriptor]
    abs_max_attribute: type[ClusterAttributeDescriptor]
    # With the AutoMode feature, the heating setpoint stays at least
    # MinSetpointDeadBand below the cooling setpoint of the same pair
    paired_setpoint_attribute: type[ClusterAttributeDescriptor]
    # True when paired_setpoint_attribute is the cooling setpoint, above this one
    paired_setpoint_above: bool


class MatterThermostatSetpointNumber(MatterRangeNumber):
    """Matter Thermostat setpoint as a Number entity.

    In the Matter Thermostat cluster, the Min/Max...SetpointLimit attributes
    are optional, defaulting to the Abs...SetpointLimit attributes, which are
    also optional and default to fixed values (native_min_value and
    native_max_value). With the AutoMode feature, the setpoints must stay
    MinSetpointDeadBand apart: older thermostats reject a write closer than
    that, newer ones move the other setpoint instead.
    """

    entity_description: MatterThermostatSetpointNumberEntityDescription

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        result = await self.write_attribute(
            value=self.entity_description.ha_to_device(value)
        )
        if status := write_error_status(result):
            # some thermostats accept a narrower range than their reported limits
            out_of_range = status == clusters.Globals.Enums.status.kConstraintError
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=(
                    "setpoint_out_of_range" if out_of_range else "setpoint_write_failed"
                ),
                translation_placeholders={
                    "name": str(self.name),
                    "status": str(status),
                },
            )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        description = self.entity_description
        if description.native_min_value is not None:
            self._attr_native_min_value = description.native_min_value
        if description.native_max_value is not None:
            self._attr_native_max_value = description.native_max_value
        super()._update_from_device()
        if (
            description.min_attribute is not None
            and self.get_matter_attribute_value(description.min_attribute) is None
            and (
                abs_min := self.get_matter_attribute_value(
                    description.abs_min_attribute
                )
            )
            is not None
        ):
            self._attr_native_min_value = description.format_min_value(abs_min)
        if (
            description.max_attribute is not None
            and self.get_matter_attribute_value(description.max_attribute) is None
            and (
                abs_max := self.get_matter_attribute_value(
                    description.abs_max_attribute
                )
            )
            is not None
        ):
            self._attr_native_max_value = description.format_max_value(abs_max)
        self._apply_dead_band()

    @callback
    def _apply_dead_band(self) -> None:
        """Keep the setpoint MinSetpointDeadBand away from the other of its pair."""
        description = self.entity_description
        feature_map = self.get_matter_attribute_value(
            clusters.Thermostat.Attributes.FeatureMap
        )
        if not feature_map or not (
            feature_map & clusters.Thermostat.Bitmaps.Feature.kAutoMode
        ):
            return
        paired = self.get_matter_attribute_value(description.paired_setpoint_attribute)
        if paired is None:
            return
        dead_band = self.get_matter_attribute_value(
            clusters.Thermostat.Attributes.MinSetpointDeadBand
        )
        if dead_band is None:
            dead_band = DEFAULT_MIN_SETPOINT_DEAD_BAND
        min_value = self.native_min_value
        max_value = self.native_max_value
        # MinSetpointDeadBand is in 0.1 °C, the setpoints in 0.01 °C
        if description.paired_setpoint_above:
            limit = (paired - dead_band * 10) / 100
            self._attr_native_max_value = max(min_value, min(max_value, limit))
        else:
            limit = (paired + dead_band * 10) / 100
            self._attr_native_min_value = min(max_value, max(min_value, limit))


class MatterStartUpColorTemperatureNumber(MatterRangeNumber):
    """Matter StartUpColorTemperatureMireds as a Number entity in Kelvin."""

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        send_value = self.entity_description.ha_to_device(value)
        if send_value is not None:
            # Devices ignore a start-up value outside their physical range
            physical_max = self.get_matter_attribute_value(
                clusters.ColorControl.Attributes.ColorTempPhysicalMaxMireds
            )
            send_value = min(send_value, physical_max or MATTER_MAX_MIREDS)
        await self.write_attribute(value=send_value)

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        super()._update_from_device()
        # A null start-up value means the previous color temperature is kept
        if self._attr_native_value is None:
            self._attr_native_value = 0


class MatterLevelControlNumber(MatterEntity, NumberEntity):
    """Representation of a Matter Attribute as a Number entity."""

    entity_description: MatterNumberEntityDescription

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set level value."""
        send_value = int(value)
        if value_convert := self.entity_description.ha_to_device:
            send_value = value_convert(value)
        await self.send_device_command(
            clusters.LevelControl.Commands.MoveToLevel(
                level=send_value,
            )
        )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        if value_convert := self.entity_description.device_to_ha:
            value = value_convert(value)
        self._attr_native_value = value


def _aqara_base_segment_count(endpoint: MatterEndpoint) -> int:
    """Return the untrimmed segment count reported by an Aqara lighting endpoint."""
    attrs = custom_clusters.AqaraLightingCluster.Attributes
    layout = endpoint.get_attribute_value(None, attrs.LEDLayoutPositions)
    if isinstance(layout, list) and layout:
        return len(layout)
    for mask_attr in (attrs.LEDGridEnableMask, attrs.SupportedLEDGridMask):
        mask = endpoint.get_attribute_value(None, mask_attr)
        # Aqara encodes the 16-byte LED grid mask big-endian with 1-based segment indices.
        if isinstance(mask, bytes) and (
            count := int.from_bytes(mask, "big").bit_length()
        ):
            return count
    return 0


def _aqara_trim_segment_count(config: Any) -> int | None:
    """Extract non-negative lightStripTrimSegmentCount from InstallationConfiguration."""
    if isinstance(
        config,
        custom_clusters.AqaraLightingCluster.Structs.AqaraInstallationConfigurationStruct,
    ) and isinstance(config.lightStripTrimSegmentCount, int):
        return max(0, int(config.lightStripTrimSegmentCount))
    return None


def _supports_aqara_light_strip_segment_count(endpoint: MatterEndpoint) -> bool:
    """Return whether the endpoint supports light strip segment count configuration."""
    if _aqara_base_segment_count(endpoint) <= 0:
        return False
    attrs = custom_clusters.AqaraLightingCluster.Attributes
    if (
        _aqara_trim_segment_count(
            endpoint.get_attribute_value(None, attrs.InstallationConfiguration)
        )
        is not None
    ):
        return True
    return bool(
        endpoint.get_attribute_value(None, attrs.LightType)
        == custom_clusters.AqaraLightingCluster.Enums.LightTypeEnum.kLightStrip
    )


class AqaraLightStripSegmentCountNumber(MatterEntity, NumberEntity):
    """Matter number entity for Aqara light strip active segment count."""

    entity_description: MatterNumberEntityDescription

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the active segment count via lightStripTrimSegmentCount."""
        base_count = _aqara_base_segment_count(self._endpoint)
        active = max(1, min(base_count, round(value)))
        trim_count = base_count - active
        current = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        struct_cls = custom_clusters.AqaraLightingCluster.Structs.AqaraInstallationConfigurationStruct
        new_config = (
            replace(current, lightStripTrimSegmentCount=trim_count)
            if isinstance(current, struct_cls)
            else struct_cls(lightStripTrimSegmentCount=trim_count)
        )
        await self.write_attribute(value=new_config)

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        base_count = _aqara_base_segment_count(self._endpoint)
        self._attr_available = self._attr_available and base_count > 0
        self._attr_native_max_value = max(1, base_count)
        if base_count <= 0:
            self._attr_native_value = None
            return
        config = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        trim = _aqara_trim_segment_count(config) or 0
        self._attr_native_value = max(1, base_count - trim)


# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="on_level",
            entity_category=EntityCategory.CONFIG,
            translation_key="on_level",
            native_max_value=255,
            native_min_value=0,
            mode=NumberMode.BOX,
            # use 255 to indicate that the value should revert to the default
            device_to_ha=lambda x: 255 if x is None else x,
            ha_to_device=lambda x: None if x == 255 else int(x),
            native_step=1,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.LevelControl.Attributes.OnLevel,),
        not_device_type=(device_types.Speaker,),
        # allow None value to account for 'default' value
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="power_on_level",
            entity_category=EntityCategory.CONFIG,
            translation_key="power_on_level",
            native_max_value=255,
            native_min_value=0,
            mode=NumberMode.BOX,
            # use 255 to indicate that the value should revert to the default
            device_to_ha=lambda x: 255 if x is None else x,
            ha_to_device=lambda x: None if x == 255 else int(x),
            native_step=1,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.LevelControl.Attributes.StartUpCurrentLevel,),
        not_device_type=(device_types.Speaker,),
        # allow None value to account for 'default' value
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="power_on_color_temperature",
            entity_category=EntityCategory.CONFIG,
            translation_key="power_on_color_temperature",
            native_unit_of_measurement=UnitOfTemperature.KELVIN,
            # use 0 to indicate that the previous color temperature is kept
            native_min_value=0,
            device_to_ha=_startup_mireds_to_kelvin,
            ha_to_device=_kelvin_to_startup_mireds,
            format_max_value=_physical_min_mireds_to_max_kelvin,
            max_attribute=clusters.ColorControl.Attributes.ColorTempPhysicalMinMireds,
            native_step=1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterStartUpColorTemperatureNumber,
        required_attributes=(
            clusters.ColorControl.Attributes.StartUpColorTemperatureMireds,
            clusters.ColorControl.Attributes.ColorTempPhysicalMinMireds,
        ),
        featuremap_contains=clusters.ColorControl.Bitmaps.Feature.kColorTemperature,
        # allow None value to account for 'previous' value
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="on_transition_time",
            entity_category=EntityCategory.CONFIG,
            translation_key="on_transition_time",
            native_max_value=65534,
            native_min_value=0,
            device_to_ha=lambda x: None if x is None else x / 10,
            ha_to_device=lambda x: round(x * 10),
            native_step=0.1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.LevelControl.Attributes.OnTransitionTime,),
        # allow None value to account for 'default' value
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="off_transition_time",
            entity_category=EntityCategory.CONFIG,
            translation_key="off_transition_time",
            native_max_value=65534,
            native_min_value=0,
            device_to_ha=lambda x: None if x is None else x / 10,
            ha_to_device=lambda x: round(x * 10),
            native_step=0.1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.LevelControl.Attributes.OffTransitionTime,),
        # allow None value to account for 'default' value
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="on_off_transition_time",
            entity_category=EntityCategory.CONFIG,
            translation_key="on_off_transition_time",
            native_max_value=65534,
            native_min_value=0,
            device_to_ha=lambda x: None if x is None else x / 10,
            ha_to_device=lambda x: round(x * 10),
            native_step=0.1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.LevelControl.Attributes.OnOffTransitionTime,),
        # allow None value to account for 'default' value
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="EveWeatherAltitude",
            device_class=NumberDeviceClass.DISTANCE,
            entity_category=EntityCategory.CONFIG,
            translation_key="altitude",
            native_max_value=9000,
            native_min_value=0,
            native_unit_of_measurement=UnitOfLength.METERS,
            native_step=1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(custom_clusters.EveCluster.Attributes.Altitude,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="ThermostatOccupiedSetback",
            entity_category=EntityCategory.CONFIG,
            translation_key="occupied_setback",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_to_ha=lambda x: None if x is None else x / 10,
            ha_to_device=lambda x: round(x * 10),
            format_min_value=lambda x: x / 10,
            format_max_value=lambda x: x / 10,
            min_attribute=clusters.Thermostat.Attributes.OccupiedSetbackMin,
            max_attribute=clusters.Thermostat.Attributes.OccupiedSetbackMax,
            native_step=0.5,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            clusters.Thermostat.Attributes.OccupiedSetback,
            clusters.Thermostat.Attributes.OccupiedSetbackMin,
            clusters.Thermostat.Attributes.OccupiedSetbackMax,
        ),
        featuremap_contains=(clusters.Thermostat.Bitmaps.Feature.kSetback),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterThermostatSetpointNumberEntityDescription(
            key="ThermostatUnoccupiedHeatingSetpoint",
            entity_category=EntityCategory.CONFIG,
            translation_key="unoccupied_heating_setpoint",
            device_class=NumberDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_to_ha=lambda x: None if x is None else x / 100,
            ha_to_device=lambda x: round(x * 100),
            format_min_value=lambda x: x / 100,
            format_max_value=lambda x: x / 100,
            min_attribute=clusters.Thermostat.Attributes.MinHeatSetpointLimit,
            max_attribute=clusters.Thermostat.Attributes.MaxHeatSetpointLimit,
            abs_min_attribute=clusters.Thermostat.Attributes.AbsMinHeatSetpointLimit,
            abs_max_attribute=clusters.Thermostat.Attributes.AbsMaxHeatSetpointLimit,
            paired_setpoint_attribute=clusters.Thermostat.Attributes.UnoccupiedCoolingSetpoint,
            paired_setpoint_above=True,
            # Spec defaults for AbsMinHeatSetpointLimit and AbsMaxHeatSetpointLimit
            native_min_value=7.0,
            native_max_value=30.0,
            # Steps finer than the °F display resolution can read back unchanged
            native_step=0.1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterThermostatSetpointNumber,
        required_attributes=(clusters.Thermostat.Attributes.UnoccupiedHeatingSetpoint,),
        optional_attributes=(
            clusters.Thermostat.Attributes.MinHeatSetpointLimit,
            clusters.Thermostat.Attributes.MaxHeatSetpointLimit,
            clusters.Thermostat.Attributes.AbsMinHeatSetpointLimit,
            clusters.Thermostat.Attributes.AbsMaxHeatSetpointLimit,
            clusters.Thermostat.Attributes.UnoccupiedCoolingSetpoint,
            clusters.Thermostat.Attributes.MinSetpointDeadBand,
        ),
        featuremap_contains=(
            clusters.Thermostat.Bitmaps.Feature.kOccupancy
            | clusters.Thermostat.Bitmaps.Feature.kHeating
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterThermostatSetpointNumberEntityDescription(
            key="ThermostatUnoccupiedCoolingSetpoint",
            entity_category=EntityCategory.CONFIG,
            translation_key="unoccupied_cooling_setpoint",
            device_class=NumberDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_to_ha=lambda x: None if x is None else x / 100,
            ha_to_device=lambda x: round(x * 100),
            format_min_value=lambda x: x / 100,
            format_max_value=lambda x: x / 100,
            min_attribute=clusters.Thermostat.Attributes.MinCoolSetpointLimit,
            max_attribute=clusters.Thermostat.Attributes.MaxCoolSetpointLimit,
            abs_min_attribute=clusters.Thermostat.Attributes.AbsMinCoolSetpointLimit,
            abs_max_attribute=clusters.Thermostat.Attributes.AbsMaxCoolSetpointLimit,
            paired_setpoint_attribute=clusters.Thermostat.Attributes.UnoccupiedHeatingSetpoint,
            paired_setpoint_above=False,
            # Spec defaults for AbsMinCoolSetpointLimit and AbsMaxCoolSetpointLimit
            native_min_value=16.0,
            native_max_value=32.0,
            native_step=0.1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterThermostatSetpointNumber,
        required_attributes=(clusters.Thermostat.Attributes.UnoccupiedCoolingSetpoint,),
        optional_attributes=(
            clusters.Thermostat.Attributes.MinCoolSetpointLimit,
            clusters.Thermostat.Attributes.MaxCoolSetpointLimit,
            clusters.Thermostat.Attributes.AbsMinCoolSetpointLimit,
            clusters.Thermostat.Attributes.AbsMaxCoolSetpointLimit,
            clusters.Thermostat.Attributes.UnoccupiedHeatingSetpoint,
            clusters.Thermostat.Attributes.MinSetpointDeadBand,
        ),
        featuremap_contains=(
            clusters.Thermostat.Bitmaps.Feature.kOccupancy
            | clusters.Thermostat.Bitmaps.Feature.kCooling
        ),
    ),
    # Matter 1.3 and earlier (ClusterRevision <= 6) limit LocalTemperatureCalibration
    # to ±2.5°C; this schema also matches when ClusterRevision is unreadable.
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="TemperatureOffset",
            device_class=NumberDeviceClass.TEMPERATURE_DELTA,
            entity_category=EntityCategory.CONFIG,
            translation_key="temperature_offset",
            native_max_value=2.5,
            native_min_value=-2.5,
            native_step=0.1,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_to_ha=lambda x: None if x is None else x / 10,
            ha_to_device=lambda x: round(x * 10),
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.Thermostat.Attributes.LocalTemperatureCalibration,
        ),
        cluster_revision_max=THERMOSTAT_EXTENDED_CALIBRATION_REVISION - 1,
    ),
    # Temperature offset, extended range (Matter 1.4+): SignedTemperature's
    # usable range, ±127 in 0.1°C units (-128 is reserved).
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="TemperatureOffset",
            device_class=NumberDeviceClass.TEMPERATURE_DELTA,
            entity_category=EntityCategory.CONFIG,
            translation_key="temperature_offset",
            native_max_value=12.7,
            native_min_value=-12.7,
            native_step=0.1,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_to_ha=lambda x: None if x is None else x / 10,
            ha_to_device=lambda x: round(x * 10),
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.Thermostat.Attributes.LocalTemperatureCalibration,
        ),
        cluster_revision_min=THERMOSTAT_EXTENDED_CALIBRATION_REVISION,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="pump_setpoint",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            translation_key="pump_setpoint",
            native_max_value=100,
            native_min_value=0.5,
            native_step=0.5,
            device_to_ha=(
                lambda x: (
                    None if x is None else min(x, 200) / 2
                )  # Matter range (1-200, capped at 200)
            ),
            ha_to_device=lambda x: round(x * 2),  # HA range 0.5-100.0%
            mode=NumberMode.SLIDER,
        ),
        entity_class=MatterLevelControlNumber,
        required_attributes=(clusters.LevelControl.Attributes.CurrentLevel,),
        device_type=(device_types.Pump,),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="PIROccupiedToUnoccupiedDelay",
            entity_category=EntityCategory.CONFIG,
            # pir_occupied_to_unoccupied_delay for old revisions
            translation_key="hold_time",
            native_max_value=65534,
            native_min_value=0,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.OccupancySensing.Attributes.PIROccupiedToUnoccupiedDelay,
        ),
        absent_attributes=(clusters.OccupancySensing.Attributes.HoldTime,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="OccupancySensingHoldTime",
            entity_category=EntityCategory.CONFIG,
            translation_key="hold_time",
            native_max_value=65534,
            native_min_value=1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.OccupancySensing.Attributes.HoldTime,),
        # HoldTime is shared by PIR-specific numbers as a required attribute.
        # Keep discovery open so this generic schema does not block them.
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="OccupancySensingPIRUnoccupiedToOccupiedDelay",
            entity_category=EntityCategory.CONFIG,
            translation_key="detection_delay",
            native_max_value=65534,
            native_min_value=0,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.OccupancySensing.Attributes.PIRUnoccupiedToOccupiedDelay,
            # This attribute is mandatory when
            # PIRUnoccupiedToOccupiedDelay is present
            clusters.OccupancySensing.Attributes.HoldTime,
        ),
        featuremap_contains=clusters.OccupancySensing.Bitmaps.Feature.kPassiveInfrared,
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="OccupancySensingPIRUnoccupiedToOccupiedThreshold",
            entity_category=EntityCategory.CONFIG,
            translation_key="detection_threshold",
            native_max_value=254,
            native_min_value=1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.OccupancySensing.Attributes.PIRUnoccupiedToOccupiedThreshold,
            clusters.OccupancySensing.Attributes.HoldTime,
        ),
        featuremap_contains=clusters.OccupancySensing.Bitmaps.Feature.kPassiveInfrared,
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="BooleanStateConfigurationCurrentSensitivityLevel",
            entity_category=EntityCategory.CONFIG,
            translation_key="sensitivity_level",
            native_min_value=1,
            native_step=1,
            device_to_ha=lambda x: x + 1,
            ha_to_device=lambda x: int(x) - 1,
            max_attribute=(
                clusters.BooleanStateConfiguration.Attributes.SupportedSensitivityLevels
            ),
            mode=NumberMode.SLIDER,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            clusters.BooleanStateConfiguration.Attributes.CurrentSensitivityLevel,
            clusters.BooleanStateConfiguration.Attributes.SupportedSensitivityLevels,
        ),
        featuremap_contains=(
            clusters.BooleanStateConfiguration.Bitmaps.Feature.kSensitivityLevel
        ),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="ValveConfigurationAndControlDefaultOpenDuration",
            entity_category=EntityCategory.CONFIG,
            translation_key="valve_configuration_and_control_default_open_duration",
            native_max_value=65534,
            native_min_value=0,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
            # use 0 to indicate that no default duration is configured
            device_to_ha=lambda x: 0 if x is None else x,
            ha_to_device=lambda x: None if x == 0 else int(x),
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.ValveConfigurationAndControl.Attributes.DefaultOpenDuration,
        ),
        allow_multi=True,
        # allow None value to account for the 'no default' state
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="MicrowaveOvenControlCookTime",
            translation_key="cook_time",
            device_class=NumberDeviceClass.DURATION,
            command=lambda value: (
                clusters.MicrowaveOvenControl.Commands.SetCookingParameters(
                    cookTime=int(value)
                )
            ),
            native_min_value=1,  # 1 second minimum cook time
            native_step=1,  # 1 second
            native_unit_of_measurement=UnitOfTime.SECONDS,
            max_attribute=clusters.MicrowaveOvenControl.Attributes.MaxCookTime,
            mode=NumberMode.SLIDER,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            clusters.MicrowaveOvenControl.Attributes.CookTime,
            clusters.MicrowaveOvenControl.Attributes.MaxCookTime,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="speaker_setpoint",
            translation_key="speaker_setpoint",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            command=lambda value: clusters.LevelControl.Commands.MoveToLevel(
                level=int(value)
            ),
            native_min_value=0,
            native_max_value=100,
            native_step=1,
            device_to_ha=lambda x: None if x is None else x,
            min_attribute=clusters.LevelControl.Attributes.MinLevel,
            max_attribute=clusters.LevelControl.Attributes.MaxLevel,
            mode=NumberMode.SLIDER,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            clusters.LevelControl.Attributes.CurrentLevel,
            clusters.LevelControl.Attributes.MinLevel,
            clusters.LevelControl.Attributes.MaxLevel,
        ),
        device_type=(device_types.Speaker,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="AutoRelockTimer",
            entity_category=EntityCategory.CONFIG,
            translation_key="auto_relock_timer",
            native_max_value=65534,
            native_min_value=0,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.DoorLock.Attributes.AutoRelockTime,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="TemperatureControlTemperatureSetpoint",
            name=None,
            translation_key="temperature_setpoint",
            command=lambda value: clusters.TemperatureControl.Commands.SetTemperature(
                targetTemperature=value
            ),
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_to_ha=lambda x: None if x is None else x / 100,
            ha_to_device=lambda x: round(x * 100),
            format_min_value=lambda x: x / 100,
            format_max_value=lambda x: x / 100,
            min_attribute=clusters.TemperatureControl.Attributes.MinTemperature,
            max_attribute=clusters.TemperatureControl.Attributes.MaxTemperature,
            step_attribute=clusters.TemperatureControl.Attributes.Step,
            format_step_value=lambda x: x / 100,
            mode=NumberMode.SLIDER,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            clusters.TemperatureControl.Attributes.TemperatureSetpoint,
            clusters.TemperatureControl.Attributes.MinTemperature,
            clusters.TemperatureControl.Attributes.MaxTemperature,
        ),
        optional_attributes=(clusters.TemperatureControl.Attributes.Step,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="InovelliLEDIndicatorIntensityOff",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_indicator_intensity_off",
            native_max_value=75,
            native_min_value=0,
            native_step=1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.InovelliCluster.Attributes.LEDIndicatorIntensityOff,
        ),
        product_id=(2, 16),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="InovelliLEDIndicatorIntensityOn",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_indicator_intensity_on",
            native_max_value=75,
            native_min_value=0,
            native_step=1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.InovelliCluster.Attributes.LEDIndicatorIntensityOn,
        ),
        product_id=(2, 16),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="DoorLockWrongCodeEntryLimit",
            entity_category=EntityCategory.CONFIG,
            translation_key="wrong_code_entry_limit",
            native_max_value=255,
            native_min_value=1,
            native_step=1,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.DoorLock.Attributes.WrongCodeEntryLimit,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="DoorLockUserCodeTemporaryDisableTime",
            entity_category=EntityCategory.CONFIG,
            translation_key="user_code_temporary_disable_time",
            native_max_value=255,
            native_min_value=1,
            native_step=1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            clusters.DoorLock.Attributes.UserCodeTemporaryDisableTime,
        ),
    ),
    # WAGO specific attributes on the WindowCovering cluster.
    # The travel times are also re-measured by the device on every full
    # travel between the end positions, so they can change without a write.
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="WagoTravelTimeUp",
            entity_category=EntityCategory.CONFIG,
            translation_key="travel_time_up",
            device_class=NumberDeviceClass.DURATION,
            native_max_value=300,
            native_min_value=0,
            native_step=0.1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
            # device stores the travel times in units of 10 ms
            device_to_ha=lambda x: None if x is None else x / 100,
            ha_to_device=lambda x: round(x * 100),
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.WindowCovering.Attributes.WagoTravelTimeUp,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="WagoTravelTimeDown",
            entity_category=EntityCategory.CONFIG,
            translation_key="travel_time_down",
            device_class=NumberDeviceClass.DURATION,
            native_max_value=300,
            native_min_value=0,
            native_step=0.1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
            device_to_ha=lambda x: None if x is None else x / 100,
            ha_to_device=lambda x: round(x * 100),
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.WindowCovering.Attributes.WagoTravelTimeDown,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="WagoSlatRotationTime",
            entity_category=EntityCategory.CONFIG,
            translation_key="slat_rotation_time",
            device_class=NumberDeviceClass.DURATION,
            native_max_value=10,
            native_min_value=0,
            native_step=0.1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            mode=NumberMode.BOX,
            # device stores the slat rotation time in milliseconds
            device_to_ha=lambda x: None if x is None else x / 1000,
            ha_to_device=lambda x: round(x * 1000),
        ),
        entity_class=MatterNumber,
        required_attributes=(clusters.WindowCovering.Attributes.WagoSlatRotationTime,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="AqaraLedStripDimmingRangeMin",
            translation_key="dimming_range_min",
            native_min_value=1,
            native_max_value=99,
            max_attribute=custom_clusters.AqaraLightingCluster.Attributes.MaxBrightness,
            format_max_value=lambda x: max(1, min(99, x - 1)),
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            native_step=1,
            mode=NumberMode.SLIDER,
            entity_category=EntityCategory.CONFIG,
            ha_to_device=int,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.MinBrightness,
        ),
        optional_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.MaxBrightness,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="AqaraLedStripDimmingRangeMax",
            translation_key="dimming_range_max",
            native_min_value=2,
            native_max_value=100,
            min_attribute=custom_clusters.AqaraLightingCluster.Attributes.MinBrightness,
            format_min_value=lambda x: min(100, max(2, x + 1)),
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            native_step=1,
            mode=NumberMode.SLIDER,
            entity_category=EntityCategory.CONFIG,
            ha_to_device=int,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.MaxBrightness,
        ),
        optional_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.MinBrightness,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="AqaraLightingInitialBrightness",
            translation_key="initial_brightness",
            native_min_value=0,
            native_max_value=50,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            native_step=1,
            mode=NumberMode.SLIDER,
            entity_category=EntityCategory.CONFIG,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.InitialBrightness,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="AqaraLightingTransitionCurvature",
            translation_key="transition_curvature",
            native_min_value=0.2,
            native_max_value=6,
            native_step=0.01,
            mode=NumberMode.BOX,
            entity_category=EntityCategory.CONFIG,
            device_to_ha=lambda x: None if x is None else round(x, 2),
            ha_to_device=float,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.LightingCurvePower,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="AqaraLedStripMusicSyncSensitivity",
            translation_key="music_sync_sensitivity",
            native_min_value=1,
            native_max_value=100,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            native_step=1,
            mode=NumberMode.SLIDER,
            entity_category=EntityCategory.CONFIG,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.MusicSyncSensitivity,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="AqaraLightStripSegmentCount",
            translation_key="segment_count",
            native_min_value=1,
            native_step=1,
            mode=NumberMode.BOX,
            entity_category=EntityCategory.CONFIG,
        ),
        entity_class=AqaraLightStripSegmentCountNumber,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.InstallationConfiguration,
        ),
        optional_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.LEDLayoutPositions,
            custom_clusters.AqaraLightingCluster.Attributes.LEDGridEnableMask,
            custom_clusters.AqaraLightingCluster.Attributes.SupportedLEDGridMask,
        ),
        vendor_id=(4447,),
        allow_none_value=True,
        endpoint_filter=_supports_aqara_light_strip_segment_count,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="AqaraAmbientSensingInstallHeight",
            translation_key="mounting_height",
            device_class=NumberDeviceClass.DISTANCE,
            native_unit_of_measurement=UnitOfLength.MILLIMETERS,
            native_min_value=1500,
            native_max_value=4000,
            native_step=10,
            mode=NumberMode.BOX,
            entity_category=EntityCategory.CONFIG,
            min_attribute=(
                custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.MinInstallHeight
            ),
            max_attribute=(
                custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.MaxInstallHeight
            ),
            ha_to_device=int,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.InstallHeightSetting,
        ),
        optional_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.MinInstallHeight,
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.MaxInstallHeight,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="ZimiSenoaMinBrightness",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_brightness_min",
            native_min_value=10,
            native_max_value=100,
            max_attribute=custom_clusters.ZimiSenoaCluster.Attributes.MaxBrightness,
            format_max_value=lambda x: max(10, min(100, x)),
            native_step=1,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            ha_to_device=int,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            custom_clusters.ZimiSenoaCluster.Attributes.MinBrightness,
        ),
        optional_attributes=(
            custom_clusters.ZimiSenoaCluster.Attributes.MaxBrightness,
        ),
        vendor_id=(ZIMI_VENDOR_ID,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="ZimiSenoaMaxBrightness",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_brightness_max",
            native_min_value=10,
            native_max_value=100,
            min_attribute=custom_clusters.ZimiSenoaCluster.Attributes.MinBrightness,
            format_min_value=lambda x: min(100, max(10, x)),
            native_step=1,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            ha_to_device=int,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            custom_clusters.ZimiSenoaCluster.Attributes.MaxBrightness,
        ),
        optional_attributes=(
            custom_clusters.ZimiSenoaCluster.Attributes.MinBrightness,
        ),
        vendor_id=(ZIMI_VENDOR_ID,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="ZimiSenoaProxIdleBrightness",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_brightness_idle",
            native_min_value=0,
            native_max_value=100,
            native_step=1,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.ZimiSenoaCluster.Attributes.ProxIdleBrightness,
        ),
        vendor_id=(ZIMI_VENDOR_ID,),
        product_id=ZIMI_SWITCH_PRODUCT_IDS,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="ZimiSenoaOnSoftTone",
            entity_category=EntityCategory.CONFIG,
            translation_key="all_buttons_led_on_white_tone",
            native_min_value=0,
            native_max_value=100,
            native_step=1,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
        entity_class=MatterNumber,
        required_attributes=(custom_clusters.ZimiSenoaCluster.Attributes.OnSoftTone,),
        vendor_id=(ZIMI_VENDOR_ID,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="ZimiSenoaOffSoftTone",
            entity_category=EntityCategory.CONFIG,
            translation_key="all_buttons_led_off_white_tone",
            native_min_value=0,
            native_max_value=100,
            native_step=1,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
        entity_class=MatterNumber,
        required_attributes=(custom_clusters.ZimiSenoaCluster.Attributes.OffSoftTone,),
        vendor_id=(ZIMI_VENDOR_ID,),
        product_id=ZIMI_SWITCH_PRODUCT_IDS,
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterNumberEntityDescription(
            key="ZimiSwitchAutoOffTime",
            entity_category=EntityCategory.CONFIG,
            translation_key="auto_off_time",
            native_min_value=1,
            native_max_value=86400,
            native_step=1,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            device_class=NumberDeviceClass.DURATION,
            mode=NumberMode.BOX,
        ),
        entity_class=MatterNumber,
        required_attributes=(
            custom_clusters.ZimiSwitchCluster.Attributes.AutoOffTimeSecond,
        ),
        vendor_id=(ZIMI_VENDOR_ID,),
    ),
    MatterDiscoverySchema(
        platform=Platform.NUMBER,
        entity_description=MatterRangeNumberEntityDescription(
            key="EnergyEvseUserMaximumChargeCurrent",
            translation_key="evse_user_max_charge_current",
            device_class=NumberDeviceClass.CURRENT,
            entity_category=EntityCategory.CONFIG,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            native_step=0.1,
            device_to_ha=lambda x: None if x is None else x / 1000,
            ha_to_device=lambda x: round(x * 1000),
            format_min_value=lambda x: x / 1000,
            format_max_value=lambda x: x / 1000,
            # the EVSE limits the value between these (spec 9.3.8.10)
            min_attribute=clusters.EnergyEvse.Attributes.MinimumChargeCurrent,
            max_attribute=clusters.EnergyEvse.Attributes.CircuitCapacity,
        ),
        entity_class=MatterRangeNumber,
        required_attributes=(
            clusters.EnergyEvse.Attributes.UserMaximumChargeCurrent,
            clusters.EnergyEvse.Attributes.MinimumChargeCurrent,
            clusters.EnergyEvse.Attributes.CircuitCapacity,
        ),
        # the current sensors of the EVSE use the same attributes
        allow_multi=True,
    ),
]
