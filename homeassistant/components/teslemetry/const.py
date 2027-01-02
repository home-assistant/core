"""Constants used by Teslemetry integration."""

from enum import StrEnum
import logging

DOMAIN = "teslemetry"
LABS_CHARGE_ON_SOLAR_FEATURE = "charge_on_solar"
CHARGE_ON_SOLAR_SWITCH_KEY = "charge_on_solar"
CHARGE_ON_SOLAR_LOWER_LIMIT_KEY = "charge_on_solar_lower_limit"
CHARGE_ON_SOLAR_LOWER_LIMIT_DEFAULT = 20
CHARGE_LIMIT_SOC_KEY = "charge_state_charge_limit_soc"

LOGGER = logging.getLogger(__package__)

# OAuth
AUTHORIZE_URL = "https://teslemetry.com/connect"
TOKEN_URL = "https://api.teslemetry.com/oauth/token"
CLIENT_ID = "homeassistant"

SUBENTRY_TYPE_VEHICLE = "vehicle"
CONF_VIN = "vin"
VEHICLE_KEY_FILE = "tesla_vehicle.key"
BLE_PARENT_KEY = f"{DOMAIN}_ble_parent"
BLE_PARENT_LOCK_KEY = f"{DOMAIN}_ble_parent_lock"
BLE_DISCONNECT_TIMEOUT = 10
BLE_ADVERTISEMENT_TIMEOUT = 5
# Nearly all stream drops reconnect within a few seconds.
STREAM_DISCONNECT_GRACE = 10

SUBENTRY_TYPE_ENERGY_SITE = "energy_site"
CONF_SITE_ID = "site_id"
CONF_LEGACY_GATEWAY = "legacy_gateway"
POWERWALL_KEY_FILE = "tesla_powerwall.key"
RSA_PARENT_KEY = f"{DOMAIN}_rsa_parent"
ISSUE_GATEWAY_NOT_FOUND = "gateway_not_found"
ISSUE_ENERGY_SITE_NOT_LOADED = "energy_site_not_loaded"
ISSUE_ENERGY_SITE_NOT_PAIRED = "energy_site_not_paired"
ISSUE_REMOTE_SERVICES_DISABLED = "remote_services_disabled"
ISSUE_INSUFFICIENT_CREDITS = "insufficient_credits"
CREDITS_URL = "https://teslemetry.com/console/credits"
ISSUE_LOCAL_CONTROL_FAILED = "local_control_failed"
ISSUE_STREAMING_ALLOWANCE = "streaming_allowance"
STREAMING_ALLOWANCE_EXCEEDED = "streaming_allowance_exceeded"
# Gateway 1 part number; these units refuse the last-5-characters login.
GATEWAY_1_PART_NUMBER = "1118431-"

ENERGY_HISTORY_FIELDS = [
    "solar_energy_exported",
    "generator_energy_exported",
    "grid_energy_imported",
    "grid_services_energy_imported",
    "grid_services_energy_exported",
    "grid_energy_exported_from_solar",
    "grid_energy_exported_from_generator",
    "grid_energy_exported_from_battery",
    "battery_energy_exported",
    "battery_energy_imported_from_grid",
    "battery_energy_imported_from_solar",
    "battery_energy_imported_from_generator",
    "consumer_energy_imported_from_grid",
    "consumer_energy_imported_from_solar",
    "consumer_energy_imported_from_battery",
    "consumer_energy_imported_from_generator",
    "total_home_usage",
    "total_battery_charge",
    "total_battery_discharge",
    "total_solar_generation",
    "total_grid_energy_exported",
]


VEHICLE_ISSUE_KEY = "key"

# Vehicle metadata "issue" values that map to an actionable repair issue, with
# an optional "learn more" URL the user can visit to resolve it. The "no_data"
# issue is intentionally ignored as it is not user-actionable.
VEHICLE_ISSUE_LEARN_MORE: dict[str, str | None] = {
    VEHICLE_ISSUE_KEY: "https://teslemetry.com/key",
    "streaming_toggle": None,
}

ISSUE_TYPE_BLE_KEY_REJECTED = "ble_key_rejected"

CHARGE_STATES = {
    "Starting": "starting",
    "Charging": "charging",
    "Stopped": "stopped",
    "Complete": "complete",
    "Disconnected": "disconnected",
    "NoPower": "no_power",
}


class TeslemetryState(StrEnum):
    """Teslemetry Vehicle States."""

    ONLINE = "online"
    ASLEEP = "asleep"
    OFFLINE = "offline"


class TeslemetryClimateSide(StrEnum):
    """Teslemetry Climate Keeper Modes."""

    DRIVER = "driver_temp"
    PASSENGER = "passenger_temp"


# Pre-refresh Model S and X reject the steering wheel heat commands.
STEERING_WHEEL_HEAT_UNSUPPORTED_CAR_TYPES = ("models", "models2", "modelx")
