"""Support for Zigbee Home Automation devices."""

import logging
from zoneinfo import ZoneInfo

import probatio
from yarl import URL
from zha.application.const import BAUD_RATES, RadioType
from zha.application.gateway import Gateway
from zha.application.helpers import ZHAData
from zha.quirks import DEVICE_REGISTRY
from zha.zigbee.device import get_device_automation_triggers
from zigpy.config import CONF_DATABASE, CONF_DEVICE, CONF_DEVICE_PATH
from zigpy.exceptions import NetworkSettingsInconsistent, TransientConnectionError

from homeassistant.components.homeassistant_hardware.helpers import (
    async_is_firmware_update_in_progress,
    async_notify_firmware_info,
    async_register_firmware_info_provider,
)
from homeassistant.components.usb import (
    USBDevice,
    async_find_moved_serial_port,
    async_register_port_event_callback,
    has_unique_serial_number,
    usb_device_from_path,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    CONF_TYPE,
    EVENT_CORE_CONFIG_UPDATE,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType

from . import homeassistant_hardware, repairs, websocket_api
from .const import (
    CONF_BAUDRATE,
    CONF_CUSTOM_QUIRKS_PATH,
    CONF_DEVICE_CONFIG,
    CONF_ENABLE_QUIRKS,
    CONF_FLOW_CONTROL,
    CONF_RADIO_TYPE,
    CONF_USB_PATH,
    CONF_ZIGPY,
    DATA_ZHA,
    DOMAIN,
    LEGACY_ZEROCONF_PORT,
)
from .helpers import (
    SIGNAL_ADD_ENTITIES,
    HAZHAData,
    ZHAGatewayProxy,
    async_update_device_path,
    create_zha_config,
    get_config_entry_unique_id,
    get_zha_data,
)
from .llm_api import async_register_llm_api
from .radio_manager import ZhaRadioManager
from .repairs.network_settings_inconsistent import warn_on_inconsistent_network_settings
from .repairs.wrong_silabs_firmware import (
    AlreadyRunningEZSP,
    warn_on_wrong_silabs_firmware,
)
from .services import async_setup_services

DEVICE_CONFIG_SCHEMA_ENTRY = probatio.Schema({probatio.Optional(CONF_TYPE): cv.string})
ZHA_CONFIG_SCHEMA = {
    probatio.Optional(CONF_BAUDRATE): cv.positive_int,
    probatio.Optional(CONF_DATABASE): cv.string,
    probatio.Optional(CONF_DEVICE_CONFIG, default={}): probatio.Schema(
        {cv.string: DEVICE_CONFIG_SCHEMA_ENTRY}
    ),
    probatio.Optional(CONF_ENABLE_QUIRKS, default=True): cv.boolean,
    probatio.Optional(CONF_ZIGPY): dict,
    probatio.Optional(CONF_RADIO_TYPE): cv.enum(RadioType),
    probatio.Optional(CONF_USB_PATH): cv.string,
    probatio.Optional(CONF_CUSTOM_QUIRKS_PATH): cv.isdir,
}
CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.Schema(
            probatio.All(
                cv.deprecated(CONF_USB_PATH, breaks_in_ha_version="2027.6.0"),
                cv.deprecated(CONF_BAUDRATE, breaks_in_ha_version="2027.6.0"),
                cv.deprecated(CONF_RADIO_TYPE, breaks_in_ha_version="2027.6.0"),
                ZHA_CONFIG_SCHEMA,
            ),
        ),
    },
    extra=probatio.ALLOW_EXTRA,
)

PLATFORMS = (
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.FAN,
    Platform.INFRARED,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.UPDATE,
    Platform.VALVE,
)


# Zigbee definitions
CENTICELSIUS = "C-100"

# Internal definitions
_LOGGER = logging.getLogger(__name__)

__all__ = [
    "DOMAIN",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up ZHA from config."""
    ha_zha_data = HAZHAData(yaml_config=config.get(DOMAIN, {}))
    hass.data[DATA_ZHA] = ha_zha_data

    async_register_firmware_info_provider(hass, DOMAIN, homeassistant_hardware)

    async_setup_services(hass)
    async_register_llm_api(hass)

    @callback
    def async_port_event_callback(
        added: set[USBDevice], removed: set[USBDevice]
    ) -> None:
        """Retry setup when the radio is connected again."""
        if not added:
            return

        for entry in hass.config_entries.async_entries(DOMAIN):
            # The setup retry backs off up to 10 minutes, and a setup that failed
            # because of wrong firmware is never retried. A running radio reconnects
            # by itself
            if entry.state is not ConfigEntryState.SETUP_RETRY and not (
                entry.state is ConfigEntryState.SETUP_ERROR
                and ha_zha_data.wrong_firmware_installed
            ):
                continue

            device_path = entry.data[CONF_DEVICE][CONF_DEVICE_PATH]

            if (
                any(
                    device_path in (device.device, device.resolved_device)
                    for device in added
                )
                or async_find_moved_serial_port(hass, device_path) is not None
            ):
                _LOGGER.debug("Radio at %s is connected again, retrying", device_path)
                hass.config_entries.async_schedule_reload(entry.entry_id)

    async_register_port_event_callback(hass, async_port_event_callback)

    return True


def _raise_if_port_in_use(hass: HomeAssistant, device_path: str) -> None:
    """Ensure that the specified serial port is not in use by a firmware update."""
    if async_is_firmware_update_in_progress(hass, device_path):
        raise ConfigEntryNotReady(
            f"Firmware update in progress for device {device_path}"
        )


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Set up ZHA.

    Will automatically load components to support devices found on the network.
    """

    # Try to perform an in-place migration if we detect that the device path can be made
    # unique
    device_path = config_entry.data[CONF_DEVICE][CONF_DEVICE_PATH]
    usb_device = await hass.async_add_executor_job(usb_device_from_path, device_path)

    if (
        usb_device is not None
        and device_path != usb_device.device
        # Identical adapters without a unique serial number share one by-id link, which
        # can point to either of them, so their path is kept as configured
        and has_unique_serial_number(usb_device)
    ):
        _LOGGER.info(
            "Migrating ZHA device path from %s to %s", device_path, usb_device.device
        )
        async_update_device_path(hass, config_entry, usb_device.device)
        device_path = usb_device.device

    # The radio may have moved between the host and a serial proxy, or between proxies
    if (new_path := async_find_moved_serial_port(hass, device_path)) is not None:
        _LOGGER.info("Following ZHA device path from %s to %s", device_path, new_path)
        async_update_device_path(hass, config_entry, new_path)
        device_path = new_path

    ha_zha_data: HAZHAData = get_zha_data(hass)
    ha_zha_data.config_entry = config_entry
    ha_zha_data.wrong_firmware_installed = False
    zha_lib_data: ZHAData = create_zha_config(hass, ha_zha_data)

    zha_gateway = await Gateway.async_from_config(zha_lib_data)

    # Load and cache device trigger information early. Quirks were registered by
    # `Gateway.async_from_config` above, so pass the resolver to quirk devices
    # and surface quirk-defined triggers (e.g. remote button presses).
    device_registry = dr.async_get(hass)
    radio_mgr = ZhaRadioManager.from_config_entry(hass, config_entry)

    async with radio_mgr.create_zigpy_app(
        connect=False, device_resolver=DEVICE_REGISTRY.resolve
    ) as app:
        for dev in app.devices.values():
            dev_entry = device_registry.async_get_device_by_identifier(
                (DOMAIN, str(dev.ieee)), config_entry.entry_id
            )

            if dev_entry is None:
                continue

            zha_lib_data.device_trigger_cache[dev_entry.id] = (
                str(dev.ieee),
                get_device_automation_triggers(dev),
            )
        ha_zha_data.device_trigger_cache = zha_lib_data.device_trigger_cache

    _LOGGER.debug("Trigger cache: %s", zha_lib_data.device_trigger_cache)

    # Check if firmware update is in progress for this device
    _raise_if_port_in_use(hass, device_path)

    try:
        await zha_gateway.async_initialize()
    except NetworkSettingsInconsistent as exc:
        await warn_on_inconsistent_network_settings(
            hass,
            config_entry=config_entry,
            old_state=exc.old_state,
            new_state=exc.new_state,
        )
        raise ConfigEntryError(
            "Network settings do not match most recent backup"
        ) from exc
    except TransientConnectionError as exc:
        raise ConfigEntryNotReady from exc
    except Exception as exc:
        _LOGGER.debug("Failed to set up ZHA", exc_info=exc)
        _raise_if_port_in_use(hass, device_path)

        if (
            not device_path.startswith("socket://")
            and RadioType[config_entry.data[CONF_RADIO_TYPE]] == RadioType.ezsp
        ):
            try:
                # Ignore all exceptions during probing, they shouldn't halt setup
                if await warn_on_wrong_silabs_firmware(
                    hass, device_path, config_entry.entry_id
                ):
                    ha_zha_data.wrong_firmware_installed = True
                    raise ConfigEntryError("Incorrect firmware installed") from exc
            except AlreadyRunningEZSP as ezsp_exc:
                raise ConfigEntryNotReady from ezsp_exc

        raise ConfigEntryNotReady from exc

    repairs.async_delete_blocking_issues(hass)

    # Set unique_id if it was not migrated previously
    if not config_entry.unique_id or not config_entry.unique_id.startswith("epid="):
        unique_id = get_config_entry_unique_id(zha_gateway.state.network_info)
        hass.config_entries.async_update_entry(config_entry, unique_id=unique_id)

    ha_zha_data.gateway_proxy = ZHAGatewayProxy(hass, config_entry, zha_gateway)

    # Ensure the gateway is torn down if setup fails after this point
    config_entry.async_on_unload(ha_zha_data.gateway_proxy.shutdown)
    # Drop the entity data of this gateway, else the next setup adds these stale
    # entities in place of its own. This can't be done in `async_unload_entry`, as
    # that isn't called after a failed setup.
    config_entry.async_on_unload(ha_zha_data.platforms.clear)

    manufacturer = zha_gateway.state.node_info.manufacturer
    model = zha_gateway.state.node_info.model

    if manufacturer is None and model is None:
        manufacturer = "Unknown"
        model = "Unknown"

    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_ZIGBEE, str(zha_gateway.state.node_info.ieee))},
        identifiers={(DOMAIN, str(zha_gateway.state.node_info.ieee))},
        name="Zigbee Coordinator",
        manufacturer=manufacturer,
        model=model,
        sw_version=zha_gateway.state.node_info.version,
    )

    websocket_api.async_load_api(hass)

    async def async_shutdown(_: Event) -> None:
        """Handle shutdown tasks."""
        assert ha_zha_data.gateway_proxy is not None
        await ha_zha_data.gateway_proxy.shutdown()

    config_entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_shutdown)
    )

    @callback
    def update_config(event: Event) -> None:
        """Handle Core config update."""
        zha_gateway.update_local_timezone(ZoneInfo(hass.config.time_zone))
        zha_gateway.config.country_code = hass.config.country

    config_entry.async_on_unload(
        hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, update_config)
    )

    if fw_info := homeassistant_hardware.get_firmware_info(hass, config_entry):
        await async_notify_firmware_info(
            hass,
            DOMAIN,
            firmware_info=fw_info,
        )

    await ha_zha_data.gateway_proxy.async_initialize_devices_and_entities()
    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    async_dispatcher_send(hass, SIGNAL_ADD_ENTITIES)


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Unload ZHA config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)

    ha_zha_data = get_zha_data(hass)
    ha_zha_data.config_entry = None
    ha_zha_data.gateway_proxy = None
    ha_zha_data.update_coordinator = None


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Migrate old entry."""
    _LOGGER.debug(
        "Migrating from version %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    if config_entry.version == 1:
        data = {
            CONF_RADIO_TYPE: config_entry.data[CONF_RADIO_TYPE],
            CONF_DEVICE: {CONF_DEVICE_PATH: config_entry.data[CONF_USB_PATH]},
        }

        baudrate = get_zha_data(hass).yaml_config.get(CONF_BAUDRATE)
        if data[CONF_RADIO_TYPE] != RadioType.deconz and baudrate in BAUD_RATES:
            data[CONF_DEVICE][CONF_BAUDRATE] = baudrate

        hass.config_entries.async_update_entry(config_entry, data=data, version=2)

    if config_entry.version == 2:
        data = {**config_entry.data}

        if data[CONF_RADIO_TYPE] == "ti_cc":
            data[CONF_RADIO_TYPE] = "znp"

        hass.config_entries.async_update_entry(config_entry, data=data, version=3)

    if config_entry.version == 3:
        data = {**config_entry.data}

        if not data[CONF_DEVICE].get(CONF_BAUDRATE):
            data[CONF_DEVICE][CONF_BAUDRATE] = {
                "deconz": 38400,
                "xbee": 57600,
                "ezsp": 57600,
                "znp": 115200,
                "zigate": 115200,
            }[data[CONF_RADIO_TYPE]]

        if not data[CONF_DEVICE].get(CONF_FLOW_CONTROL):
            data[CONF_DEVICE][CONF_FLOW_CONTROL] = None

        hass.config_entries.async_update_entry(config_entry, data=data, version=4)

    if config_entry.version == 4:
        radio_mgr = ZhaRadioManager.from_config_entry(hass, config_entry)
        await radio_mgr.async_read_backups_from_database()

        if radio_mgr.backups:
            # We migrate all ZHA config entries to use a `unique_id` specific to the
            # Zigbee network, not to the hardware
            backup = radio_mgr.backups[0]
            hass.config_entries.async_update_entry(
                config_entry,
                unique_id=get_config_entry_unique_id(backup.network_info),
                version=5,
            )
        else:
            # If no backups are available, the unique_id will be set when the network is
            # loaded during setup
            hass.config_entries.async_update_entry(
                config_entry,
                version=5,
            )

    if config_entry.version == 5 and config_entry.minor_version < 2:
        data = {**config_entry.data, CONF_DEVICE: {**config_entry.data[CONF_DEVICE]}}
        device_path = data[CONF_DEVICE][CONF_DEVICE_PATH]

        if device_path.startswith(("socket://", "tcp://")):
            url = URL(device_path)
            if url.explicit_port is None:
                data[CONF_DEVICE][CONF_DEVICE_PATH] = str(
                    url.with_port(LEGACY_ZEROCONF_PORT)
                )

        hass.config_entries.async_update_entry(
            config_entry, data=data, version=5, minor_version=2
        )

    _LOGGER.info(
        "Migration to version %s.%s successful",
        config_entry.version,
        config_entry.minor_version,
    )
