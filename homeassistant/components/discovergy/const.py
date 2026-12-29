"""Constants for the Discovergy integration."""

from dataclasses import dataclass

from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

DOMAIN = "discovergy"
MANUFACTURER = "inexogy"

# Raw API values for electricity energy are in 1e-10 kWh units
ELECTRICITY_ENERGY_SCALE = 10_000_000_000
# Raw API values for gas volume are in 1e-3 m³ units
GAS_VOLUME_SCALE = 1000


@dataclass(frozen=True, kw_only=True)
class StatisticDescription:
    """Describe a counter imported as external statistic."""

    key: str
    suffix: str
    name: str
    scale: int
    unit_class: str
    unit: str


STATISTIC_DESCRIPTIONS: dict[str, tuple[StatisticDescription, ...]] = {
    "ELECTRICITY": (
        StatisticDescription(
            key="energy",
            suffix="energy",
            name="consumption",
            scale=ELECTRICITY_ENERGY_SCALE,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit=UnitOfEnergy.KILO_WATT_HOUR,
        ),
        StatisticDescription(
            key="energyOut",
            suffix="energy_out",
            name="production",
            scale=ELECTRICITY_ENERGY_SCALE,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit=UnitOfEnergy.KILO_WATT_HOUR,
        ),
    ),
    "GAS": (
        StatisticDescription(
            key="volume",
            suffix="volume",
            name="consumption",
            scale=GAS_VOLUME_SCALE,
            unit_class=VolumeConverter.UNIT_CLASS,
            unit=UnitOfVolume.CUBIC_METERS,
        ),
    ),
}
