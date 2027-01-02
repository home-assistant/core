"""Support for Switchbot devices."""

import logging
from typing import Any

import switchbot

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_MAC,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SENSOR_TYPE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CURTAIN_SPEED,
    CONF_ENCRYPTION_KEY,
    CONF_KEY_ID,
    CONF_RETRY_COUNT,
    CONNECTABLE_SUPPORTED_MODEL_TYPES,
    DEFAULT_CURTAIN_SPEED,
    DEFAULT_RETRY_COUNT,
    DEPRECATED_MODEL_TYPE_MIGRATIONS,
    DEPRECATED_SENSOR_TYPE_AIR_PURIFIER,
    DEPRECATED_SENSOR_TYPE_AIR_PURIFIER_TABLE,
    DEPRECATED_SENSOR_TYPE_HYGROMETER_CO2,
    DOMAIN,
    ENCRYPTED_MODELS,
    HASS_SENSOR_TYPE_TO_SWITCHBOT_MODEL,
    NON_CONNECTABLE_SUPPORTED_MODEL_TYPES,
    SupportedModels,
)
from .coordinator import SwitchbotConfigEntry, SwitchbotDataUpdateCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


PLATFORMS_BY_TYPE = {
    SupportedModels.BULB.value: [Platform.SENSOR, Platform.LIGHT],
    SupportedModels.LIGHT_STRIP.value: [Platform.SENSOR, Platform.LIGHT],
    SupportedModels.CEILING_LIGHT.value: [Platform.SENSOR, Platform.LIGHT],
    SupportedModels.CEILING_LIGHT_PRO.value: [Platform.SENSOR, Platform.LIGHT],
    SupportedModels.BOT.value: [Platform.BUTTON, Platform.SWITCH, Platform.SENSOR],
    SupportedModels.PLUG_MINI_US.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.PLUG_MINI_JP.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.CURTAIN.value: [
        Platform.COVER,
        Platform.BINARY_SENSOR,
        Platform.SENSOR,
    ],
    SupportedModels.CURTAIN_3.value: [
        Platform.COVER,
        Platform.BINARY_SENSOR,
        Platform.SENSOR,
    ],
    SupportedModels.METER.value: [Platform.SENSOR],
    SupportedModels.METER_PLUS.value: [Platform.SENSOR],
    SupportedModels.METER_PRO.value: [
        Platform.BUTTON,
        Platform.SENSOR,
        Platform.SELECT,
    ],
    SupportedModels.INDOOR_OUTDOOR_THERMO_HYGROMETER.value: [Platform.SENSOR],
    SupportedModels.METER_PRO_CO2.value: [
        Platform.BUTTON,
        Platform.NUMBER,
        Platform.SENSOR,
        Platform.SELECT,
    ],
    SupportedModels.CONTACT.value: [
        Platform.BINARY_SENSOR,
        Platform.EVENT,
        Platform.SENSOR,
    ],
    SupportedModels.MOTION.value: [Platform.BINARY_SENSOR, Platform.SENSOR],
    SupportedModels.PRESENCE_SENSOR.value: [Platform.BINARY_SENSOR, Platform.SENSOR],
    SupportedModels.HUMIDIFIER.value: [Platform.HUMIDIFIER, Platform.SENSOR],
    SupportedModels.LOCK.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.LOCK_PRO.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.BLIND_TILT.value: [
        Platform.COVER,
        Platform.BINARY_SENSOR,
        Platform.SENSOR,
    ],
    SupportedModels.HUB2.value: [Platform.SENSOR],
    SupportedModels.RELAY_SWITCH_1PM.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.RELAY_SWITCH_1.value: [Platform.SWITCH],
    SupportedModels.LEAK.value: [Platform.BINARY_SENSOR, Platform.SENSOR],
    SupportedModels.REMOTE.value: [Platform.SENSOR],
    SupportedModels.ROLLER_SHADE.value: [
        Platform.COVER,
        Platform.BINARY_SENSOR,
        Platform.SENSOR,
    ],
    SupportedModels.HUBMINI_MATTER.value: [Platform.SENSOR],
    SupportedModels.CIRCULATOR_FAN.value: [Platform.FAN, Platform.SENSOR],
    SupportedModels.STANDING_FAN.value: [
        Platform.FAN,
        Platform.SELECT,
        Platform.NUMBER,
        Platform.SWITCH,
        Platform.SENSOR,
    ],
    SupportedModels.CIRCULATOR_FAN_PRO.value: [
        Platform.FAN,
        Platform.LIGHT,
        Platform.SENSOR,
        Platform.SWITCH,
    ],
    SupportedModels.MODERN_CEILING_FAN.value: [
        Platform.FAN,
        Platform.LIGHT,
        Platform.SENSOR,
        Platform.SWITCH,
    ],
    SupportedModels.S10_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.S20_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.K10_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.K10_PRO_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.K10_PRO_COMBO_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.K11_PLUS_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.K20_VACUUM.value: [Platform.VACUUM, Platform.SENSOR],
    SupportedModels.HUB3.value: [Platform.SENSOR, Platform.BINARY_SENSOR],
    SupportedModels.HUB4.value: [Platform.SENSOR, Platform.BINARY_SENSOR],
    SupportedModels.LOCK_LITE.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.LOCK_ULTRA.value: [
        Platform.BINARY_SENSOR,
        Platform.BUTTON,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.AIR_PURIFIER_JP.value: [
        Platform.FAN,
        Platform.SENSOR,
        Platform.BUTTON,
        Platform.SWITCH,
        Platform.LIGHT,
    ],
    SupportedModels.AIR_PURIFIER_US.value: [
        Platform.FAN,
        Platform.SENSOR,
        Platform.BUTTON,
        Platform.SWITCH,
        Platform.LIGHT,
    ],
    SupportedModels.AIR_PURIFIER_TABLE_JP.value: [
        Platform.FAN,
        Platform.SENSOR,
        Platform.BUTTON,
        Platform.SWITCH,
        Platform.LIGHT,
    ],
    SupportedModels.AIR_PURIFIER_TABLE_US.value: [
        Platform.FAN,
        Platform.SENSOR,
        Platform.BUTTON,
        Platform.SWITCH,
        Platform.LIGHT,
    ],
    SupportedModels.EVAPORATIVE_HUMIDIFIER.value: [
        Platform.HUMIDIFIER,
        Platform.SENSOR,
    ],
    SupportedModels.FLOOR_LAMP.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.STRIP_LIGHT_3.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.RGBICWW_FLOOR_LAMP.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.RGBICWW_LIGHT_BARS.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.RGBICWW_STRIP_LIGHT.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.PERMANENT_OUTDOOR_LIGHT.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.PLUG_MINI_EU.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.OUTDOOR_PLUG_EU.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.PLUG_MINI_IT.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.RELAY_SWITCH_2PM.value: [Platform.SWITCH, Platform.SENSOR],
    SupportedModels.GARAGE_DOOR_OPENER.value: [Platform.COVER, Platform.SENSOR],
    SupportedModels.CLIMATE_PANEL.value: [
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.EVENT,
    ],
    SupportedModels.SMART_THERMOSTAT_RADIATOR.value: [
        Platform.CLIMATE,
        Platform.SENSOR,
    ],
    SupportedModels.ART_FRAME.value: [
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.BUTTON,
    ],
    SupportedModels.ART_FRAME_2.value: [
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.BUTTON,
    ],
    SupportedModels.E_INK_PHOTO_MAGNET.value: [
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.BUTTON,
    ],
    SupportedModels.KEYPAD.value: [Platform.SENSOR, Platform.BINARY_SENSOR],
    SupportedModels.KEYPAD_VISION.value: [
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.EVENT,
    ],
    SupportedModels.KEYPAD_VISION_PRO.value: [
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.EVENT,
    ],
    SupportedModels.LOCK_VISION.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.LOCK_VISION_PRO.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.LOCK_PRO_WIFI.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.LOCK_NANO.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.LOCK_ULTRA_MAX.value: [
        Platform.BINARY_SENSOR,
        Platform.LOCK,
        Platform.SENSOR,
    ],
    SupportedModels.WEATHER_STATION.value: [Platform.SENSOR],
    SupportedModels.UNIVERSAL_REMOTE.value: [
        Platform.BINARY_SENSOR,
        Platform.SENSOR,
    ],
    SupportedModels.CANDLE_WARMER_LAMP.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.RGBIC_NEON_ROPE_LIGHT.value: [Platform.LIGHT, Platform.SENSOR],
    SupportedModels.RGBIC_NEON_WIRE_ROPE_LIGHT.value: [
        Platform.LIGHT,
        Platform.SENSOR,
    ],
}
CLASS_BY_DEVICE = {
    SupportedModels.CEILING_LIGHT.value: switchbot.SwitchbotCeilingLight,
    SupportedModels.CEILING_LIGHT_PRO.value: switchbot.SwitchbotCeilingLight,
    SupportedModels.CURTAIN.value: switchbot.SwitchbotCurtain,
    SupportedModels.CURTAIN_3.value: switchbot.SwitchbotCurtain,
    SupportedModels.BOT.value: switchbot.Switchbot,
    SupportedModels.PLUG_MINI_US.value: switchbot.SwitchbotPlugMini,
    SupportedModels.PLUG_MINI_JP.value: switchbot.SwitchbotPlugMini,
    SupportedModels.BULB.value: switchbot.SwitchbotBulb,
    SupportedModels.LIGHT_STRIP.value: switchbot.SwitchbotLightStrip,
    SupportedModels.HUMIDIFIER.value: switchbot.SwitchbotHumidifier,
    SupportedModels.LOCK.value: switchbot.SwitchbotLock,
    SupportedModels.LOCK_PRO.value: switchbot.SwitchbotLock,
    SupportedModels.BLIND_TILT.value: switchbot.SwitchbotBlindTilt,
    SupportedModels.RELAY_SWITCH_1PM.value: switchbot.SwitchbotRelaySwitch,
    SupportedModels.RELAY_SWITCH_1.value: switchbot.SwitchbotRelaySwitch,
    SupportedModels.ROLLER_SHADE.value: switchbot.SwitchbotRollerShade,
    SupportedModels.CIRCULATOR_FAN.value: switchbot.SwitchbotFan,
    SupportedModels.STANDING_FAN.value: switchbot.SwitchbotStandingFan,
    SupportedModels.CIRCULATOR_FAN_PRO.value: switchbot.SwitchbotCirculatorFanPro,
    SupportedModels.MODERN_CEILING_FAN.value: switchbot.SwitchbotModernCeilingFan,
    SupportedModels.UNIVERSAL_REMOTE.value: switchbot.SwitchbotUniversalRemote,
    SupportedModels.S10_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.S20_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.K10_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.K10_PRO_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.K10_PRO_COMBO_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.K11_PLUS_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.K20_VACUUM.value: switchbot.SwitchbotVacuum,
    SupportedModels.LOCK_LITE.value: switchbot.SwitchbotLock,
    SupportedModels.LOCK_ULTRA.value: switchbot.SwitchbotLockUltra,
    SupportedModels.AIR_PURIFIER_JP.value: switchbot.SwitchbotAirPurifier,
    SupportedModels.AIR_PURIFIER_US.value: switchbot.SwitchbotAirPurifier,
    SupportedModels.AIR_PURIFIER_TABLE_JP.value: switchbot.SwitchbotAirPurifier,
    SupportedModels.AIR_PURIFIER_TABLE_US.value: switchbot.SwitchbotAirPurifier,
    SupportedModels.EVAPORATIVE_HUMIDIFIER.value: (
        switchbot.SwitchbotEvaporativeHumidifier
    ),
    SupportedModels.FLOOR_LAMP.value: switchbot.SwitchbotStripLight3,
    SupportedModels.STRIP_LIGHT_3.value: switchbot.SwitchbotStripLight3,
    SupportedModels.RGBICWW_FLOOR_LAMP.value: switchbot.SwitchbotRgbicLight,
    SupportedModels.RGBICWW_LIGHT_BARS.value: switchbot.SwitchbotRgbicLight,
    SupportedModels.RGBICWW_STRIP_LIGHT.value: switchbot.SwitchbotRgbicLight,
    SupportedModels.PERMANENT_OUTDOOR_LIGHT.value: (
        switchbot.SwitchbotPermanentOutdoorLight
    ),
    SupportedModels.PLUG_MINI_EU.value: switchbot.SwitchbotRelaySwitch,
    SupportedModels.OUTDOOR_PLUG_EU.value: switchbot.SwitchbotOutdoorPlug,
    SupportedModels.PLUG_MINI_IT.value: switchbot.SwitchbotRelaySwitch,
    SupportedModels.RELAY_SWITCH_2PM.value: switchbot.SwitchbotRelaySwitch2PM,
    SupportedModels.GARAGE_DOOR_OPENER.value: switchbot.SwitchbotGarageDoorOpener,
    SupportedModels.SMART_THERMOSTAT_RADIATOR.value: (
        switchbot.SwitchbotSmartThermostatRadiator
    ),
    SupportedModels.ART_FRAME.value: switchbot.SwitchbotArtFrame,
    SupportedModels.ART_FRAME_2.value: switchbot.SwitchbotArtFrame2,
    SupportedModels.E_INK_PHOTO_MAGNET.value: switchbot.SwitchbotEInkPhotoMagnet,
    SupportedModels.KEYPAD_VISION.value: switchbot.SwitchbotKeypadVision,
    SupportedModels.KEYPAD_VISION_PRO.value: switchbot.SwitchbotKeypadVision,
    SupportedModels.METER_PRO.value: switchbot.SwitchbotMeterPro,
    SupportedModels.METER_PRO_CO2.value: switchbot.SwitchbotMeterProCO2,
    SupportedModels.LOCK_VISION_PRO.value: switchbot.SwitchbotLock,
    SupportedModels.LOCK_VISION.value: switchbot.SwitchbotLock,
    SupportedModels.LOCK_PRO_WIFI.value: switchbot.SwitchbotLock,
    SupportedModels.LOCK_NANO.value: switchbot.SwitchbotLock,
    SupportedModels.LOCK_ULTRA_MAX.value: switchbot.SwitchbotLockUltra,
    SupportedModels.CANDLE_WARMER_LAMP.value: switchbot.SwitchbotCandleWarmerLamp,
    SupportedModels.RGBIC_NEON_ROPE_LIGHT.value: switchbot.SwitchbotRgbicNeonLight,
    SupportedModels.RGBIC_NEON_WIRE_ROPE_LIGHT.value: switchbot.SwitchbotRgbicNeonLight,
}


_LOGGER = logging.getLogger(__name__)


def _migrate_deprecated_air_purifier_type(
    hass: HomeAssistant, entry: SwitchbotConfigEntry
) -> bool:
    """Migrate deprecated air purifier sensor types introduced before pySwitchbot 2.0.0.

    The old library used a single AIR_PURIFIER/AIR_PURIFIER_TABLE type; the new
    library distinguishes by region (JP/US). The correct type can be detected from
    the BLE advertisement local name without connecting or using encryption keys.

    Returns True if migration succeeded, False if device is not in range yet.
    """
    address: str = entry.data[CONF_ADDRESS]
    if service_info := bluetooth.async_last_service_info(
        hass, address.upper(), connectable=True
    ):
        parsed_adv = switchbot.parse_advertisement_data(
            service_info.device, service_info.advertisement
        )
        if (
            parsed_adv
            and (adv_model := parsed_adv.data.get("modelName"))
            in CONNECTABLE_SUPPORTED_MODEL_TYPES
        ):
            hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_SENSOR_TYPE: str(CONNECTABLE_SUPPORTED_MODEL_TYPES[adv_model]),
                },
            )
            return True
    return False


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Switchbot Devices component."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SwitchbotConfigEntry) -> None:
    """Set up Switchbot from a config entry."""
    assert entry.unique_id is not None
    if CONF_ADDRESS not in entry.data and CONF_MAC in entry.data:
        # Bleak uses addresses not mac addresses which are actually
        # UUIDs on some platforms (MacOS).
        mac = entry.data[CONF_MAC]
        if "-" not in mac:
            mac = dr.format_mac(mac)
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_ADDRESS: mac},
        )

    # Migrate deprecated air purifier sensor types introduced before pySwitchbot 2.0.0.
    if entry.data.get(CONF_SENSOR_TYPE) in (
        DEPRECATED_SENSOR_TYPE_AIR_PURIFIER,
        DEPRECATED_SENSOR_TYPE_AIR_PURIFIER_TABLE,
    ) and not _migrate_deprecated_air_purifier_type(hass, entry):
        # Device was not in range; retry when it starts advertising again.
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_not_found_error",
            translation_placeholders={
                "sensor_type": entry.data[CONF_SENSOR_TYPE],
                "address": entry.data[CONF_ADDRESS],
                "reason": bluetooth.async_address_reachability_diagnostics(
                    hass,
                    entry.data[CONF_ADDRESS].upper(),
                    BluetoothReachabilityIntent.CONNECTION,
                ),
            },
        )

    sensor_type: str = entry.data[CONF_SENSOR_TYPE]
    switchbot_model = HASS_SENSOR_TYPE_TO_SWITCHBOT_MODEL[sensor_type]
    # connectable means we can make connections to the device
    connectable = (
        switchbot_model in CONNECTABLE_SUPPORTED_MODEL_TYPES
        and switchbot_model not in NON_CONNECTABLE_SUPPORTED_MODEL_TYPES
    )
    address: str = entry.data[CONF_ADDRESS]

    await switchbot.close_stale_connections_by_address(address)

    ble_device = bluetooth.async_ble_device_from_address(
        hass, address.upper(), connectable
    )
    if not ble_device:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_not_found_error",
            translation_placeholders={
                "sensor_type": sensor_type,
                "address": address,
                "reason": bluetooth.async_address_reachability_diagnostics(
                    hass,
                    address.upper(),
                    BluetoothReachabilityIntent.CONNECTION
                    if connectable
                    else BluetoothReachabilityIntent.PASSIVE_ADVERTISEMENT,
                ),
            },
        )

    cls = CLASS_BY_DEVICE.get(sensor_type, switchbot.SwitchbotDevice)
    if switchbot_model in ENCRYPTED_MODELS:
        try:
            device = cls(
                device=ble_device,
                key_id=entry.data.get(CONF_KEY_ID),
                encryption_key=entry.data.get(CONF_ENCRYPTION_KEY),
                retry_count=entry.options[CONF_RETRY_COUNT],
                model=switchbot_model,
            )
        except ValueError as error:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="value_error",
                translation_placeholders={"error": str(error)},
            ) from error
    else:
        device = cls(
            device=ble_device,
            password=entry.data.get(CONF_PASSWORD),
            retry_count=entry.options[CONF_RETRY_COUNT],
        )

    coordinator = entry.runtime_data = SwitchbotDataUpdateCoordinator(
        hass,
        _LOGGER,
        ble_device,
        device,
        entry.unique_id,
        entry.data.get(CONF_NAME, entry.title),
        connectable,
        switchbot_model,
        entry,
    )
    entry.async_on_unload(
        device.subscribe(coordinator.async_update_device_registry_versions)
    )
    entry.async_on_unload(coordinator.async_start())
    if not await coordinator.async_wait_ready():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="advertising_state_error",
            translation_placeholders={"address": address},
        )

    await hass.config_entries.async_forward_entry_setups(
        entry, PLATFORMS_BY_TYPE[sensor_type]
    )
    # The device registry entry only exists once the platforms above have
    # created their entities, so apply any version already learned by the
    # initial poll that ran while the device was starting up.
    coordinator.async_update_device_registry_versions()


def _entry_address(entry: SwitchbotConfigEntry) -> str:
    """Return the normalized address for a config entry."""
    if address := entry.data.get(CONF_ADDRESS):
        return address
    mac: str = entry.data[CONF_MAC]
    return mac if "-" in mac else dr.format_mac(mac)


def _migrate_deprecated_model_type(
    hass: HomeAssistant, entry: SwitchbotConfigEntry, sensor_type: str
) -> SupportedModels | None:
    """Resolve a deprecated sensor type from its BLE advertisements."""
    model_migrations = DEPRECATED_MODEL_TYPE_MIGRATIONS[sensor_type]
    address = _entry_address(entry).upper()
    # The model is only in the scan response, which passive scanners never
    # receive, so the best advertisement alone may not identify the device.
    scanner_devices = bluetooth.async_scanner_devices_by_address(
        hass, address, connectable=False
    )
    advertisements = [
        (scanner_device.ble_device, scanner_device.advertisement)
        for scanner_device in scanner_devices
    ]
    if service_info := bluetooth.async_last_service_info(
        hass, address, connectable=True
    ) or bluetooth.async_last_service_info(hass, address, connectable=False):
        advertisements.insert(0, (service_info.device, service_info.advertisement))
    for device, advertisement in advertisements:
        parsed_adv = switchbot.parse_advertisement_data(device, advertisement)
        if parsed_adv and (adv_model := parsed_adv.data.get("modelName")):
            return model_migrations.get(adv_model)
    # Keep a legacy type that is still supported instead of blocking setup
    # while the device is only heard without a scan response.
    if scanner_devices and sensor_type in SupportedModels:
        return SupportedModels(sensor_type)
    return None


async def async_migrate_entry(hass: HomeAssistant, entry: SwitchbotConfigEntry) -> None:
    """Migrate old entry."""
    version = entry.version
    minor_version = entry.minor_version
    _LOGGER.debug("Migrating from version %s.%s", version, minor_version)

    if version == 1:
        new_options: dict[str, Any] = {**entry.options}
        new_data: dict[str, Any] = {**entry.data}

        if CONF_RETRY_COUNT not in new_options:
            new_options[CONF_RETRY_COUNT] = DEFAULT_RETRY_COUNT

        sensor_type = entry.data.get(CONF_SENSOR_TYPE)
        if (
            sensor_type in (SupportedModels.CURTAIN, SupportedModels.CURTAIN_3)
            and CONF_CURTAIN_SPEED not in new_options
        ):
            new_options[CONF_CURTAIN_SPEED] = DEFAULT_CURTAIN_SPEED

        if sensor_type == DEPRECATED_SENSOR_TYPE_HYGROMETER_CO2:
            new_data[CONF_SENSOR_TYPE] = SupportedModels.METER_PRO_CO2
        elif sensor_type in DEPRECATED_MODEL_TYPE_MIGRATIONS:
            if migrated_type := _migrate_deprecated_model_type(
                hass, entry, sensor_type
            ):
                new_data[CONF_SENSOR_TYPE] = migrated_type
            else:
                address = _entry_address(entry)
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="model_not_determined_error",
                    translation_placeholders={
                        "sensor_type": sensor_type,
                        "address": address,
                        "reason": bluetooth.async_address_reachability_diagnostics(
                            hass,
                            address.upper(),
                            BluetoothReachabilityIntent.ACTIVE_ADVERTISEMENT,
                        ),
                    },
                )

        hass.config_entries.async_update_entry(
            entry,
            data=new_data,
            options=new_options,
            version=2,
            minor_version=1,
        )
        _LOGGER.debug("Migration to version 2.1 successful")


async def async_unload_entry(hass: HomeAssistant, entry: SwitchbotConfigEntry) -> None:
    """Unload a config entry."""
    sensor_type = entry.data[CONF_SENSOR_TYPE]
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, PLATFORMS_BY_TYPE[sensor_type]
    )
