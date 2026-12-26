"""GoodWe PV inverter numeric settings entities."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, override

from goodwe import Inverter, InverterError
from goodwe.exceptions import RequestRejectedException

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import GoodweConfigEntry

_LOGGER = logging.getLogger(__name__)

FAST_CHARGING_POWER = "fast_charging_power"
FAST_CHARGING_SOC = "fast_charging_soc"

# GoodWe documents Modbus register 45353 (BattChargeCurrMax) as an unsigned
# 16-bit value with gain 10 and range [0, 1000], i.e. 0-100.0 A in 0.1 A steps.
# This is the range of the register itself, not a per-model hardware limit:
# the inverter and the battery BMS still enforce their own limits.
BATTERY_CHARGE_CURRENT_MAX = 100


@dataclass(frozen=True, kw_only=True)
class GoodweNumberEntityDescription(NumberEntityDescription):
    """Class describing Goodwe number entities."""

    getter: Callable[[Inverter], Awaitable[float]]
    setter: Callable[[Inverter, float], Awaitable[None]]
    filter: Callable[[Inverter], bool]
    # Converts the requested value to the value written to the inverter.
    # Whole-number settings use int; decimal settings preserve the float.
    converter: Callable[[float], float] = int


def _get_setting_unit(inverter: Inverter, setting: str) -> str:
    """Return the unit of an inverter setting."""
    return next((s.unit for s in inverter.settings() if s.id_ == setting), "")


def _has_setting(inverter: Inverter, setting: str) -> bool:
    """Return whether the inverter advertises an inverter setting."""
    return any(s.id_ == setting for s in inverter.settings())


NUMBERS = (
    # Only one of the export limits are added.
    # Availability is checked in the filter method.
    # Export limit in W
    GoodweNumberEntityDescription(
        key="grid_export_limit",
        translation_key="grid_export_limit",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        native_step=100,
        native_min_value=0,
        native_max_value=10000,
        getter=lambda inv: inv.get_grid_export_limit(),
        setter=lambda inv, val: inv.set_grid_export_limit(val),
        filter=lambda inv: _get_setting_unit(inv, "grid_export_limit") != "%",
    ),
    # Export limit in %
    GoodweNumberEntityDescription(
        key="grid_export_limit",
        translation_key="grid_export_limit",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=200,
        getter=lambda inv: inv.get_grid_export_limit(),
        setter=lambda inv, val: inv.set_grid_export_limit(val),
        filter=lambda inv: _get_setting_unit(inv, "grid_export_limit") == "%",
    ),
    GoodweNumberEntityDescription(
        key="battery_discharge_depth",
        translation_key="battery_discharge_depth",
        icon="mdi:battery-arrow-down",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=99,
        getter=lambda inv: inv.get_ongrid_battery_dod(),
        setter=lambda inv, val: inv.set_ongrid_battery_dod(val),
        filter=lambda inv: True,
    ),
    # Battery charge current limit in A (inverter side, BMS limits still apply).
    # Only added when the inverter advertises the setting.
    GoodweNumberEntityDescription(
        key="battery_charge_current",
        translation_key="battery_charge_current",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        mode=NumberMode.BOX,
        native_step=0.1,
        native_min_value=0,
        native_max_value=BATTERY_CHARGE_CURRENT_MAX,
        getter=lambda inv: inv.read_setting("battery_charge_current"),
        setter=lambda inv, val: inv.write_setting("battery_charge_current", val),
        filter=lambda inv: _has_setting(inv, "battery_charge_current"),
        converter=float,
    ),
    # Target SoC of fast charging (immediate battery charge).
    GoodweNumberEntityDescription(
        key=FAST_CHARGING_SOC,
        translation_key=FAST_CHARGING_SOC,
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting(FAST_CHARGING_SOC),
        setter=lambda inv, val: inv.write_setting(FAST_CHARGING_SOC, val),
        filter=lambda inv: _has_setting(inv, FAST_CHARGING_SOC),
    ),
    # Fast charging power as % of the inverter rated power.
    GoodweNumberEntityDescription(
        key=FAST_CHARGING_POWER,
        translation_key=FAST_CHARGING_POWER,
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=PERCENTAGE,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        getter=lambda inv: inv.read_setting(FAST_CHARGING_POWER),
        setter=lambda inv, val: inv.write_setting(FAST_CHARGING_POWER, val),
        filter=lambda inv: _has_setting(inv, FAST_CHARGING_POWER),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GoodweConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the inverter select entities from a config entry."""
    inverter = config_entry.runtime_data.inverter
    device_info = config_entry.runtime_data.device_info

    entities = []

    for description in filter(lambda dsc: dsc.filter(inverter), NUMBERS):
        try:
            current_value = await description.getter(inverter)
        except InverterError, ValueError:
            # Inverter model does not support this setting
            _LOGGER.debug("Could not read inverter setting %s", description.key)
            continue
        if current_value is None:
            # Inverter rejected reading this setting
            _LOGGER.debug("No value for inverter setting %s", description.key)
            continue

        entities.append(
            InverterNumberEntity(device_info, description, inverter, current_value)
        )

    async_add_entities(entities)


class InverterNumberEntity(NumberEntity):
    """Inverter numeric setting entity."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    entity_description: GoodweNumberEntityDescription

    def __init__(
        self,
        device_info: DeviceInfo,
        description: GoodweNumberEntityDescription,
        inverter: Inverter,
        current_value: float,
    ) -> None:
        """Initialize the number inverter setting entity."""
        self.entity_description = description
        # Legacy format, kept as migrating existing unique IDs is not worth the risk
        self._attr_unique_id = f"{DOMAIN}-{description.key}-{inverter.serial_number}"  # pylint: disable=home-assistant-entity-unique-id-redundant-domain
        self._attr_device_info = device_info
        self._attr_native_value = float(current_value)
        self._inverter: Inverter = inverter
        # Larger inverters can export more than the default maximum; inverter
        # families that don't report their rated power leave it at 0
        if description.native_unit_of_measurement == UnitOfPower.WATT:
            if TYPE_CHECKING:
                assert description.native_max_value is not None
            self._attr_native_max_value = max(
                description.native_max_value, inverter.rated_power
            )

    async def async_update(self) -> None:
        """Get the current value from inverter."""
        value = await self.entity_description.getter(self._inverter)
        self._attr_native_value = float(value)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        native_value = self.entity_description.converter(value)
        try:
            await self.entity_description.setter(self._inverter, native_value)
        except RequestRejectedException as err:
            # The inverter validates some values against its current state,
            # e.g. a fast charging SoC not above the current battery SoC.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="setting_rejected",
                translation_placeholders={"value": f"{native_value:g}"},
            ) from err
        except InverterError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="write_failed"
            ) from err
        self._attr_native_value = float(native_value)
        self.async_write_ha_state()
