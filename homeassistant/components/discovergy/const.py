"""Constants for the Discovergy integration."""

DOMAIN = "discovergy"
MANUFACTURER = "inexogy"

# Raw API values for electricity energy are in 1e-10 kWh units
ELECTRICITY_ENERGY_SCALE = 10_000_000_000
# Raw API values for gas volume are in 1e-3 m³ units
GAS_VOLUME_SCALE = 1000
