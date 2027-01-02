"""The Shelly integration."""

import asyncio
from functools import partial
from typing import Final

from aioshelly.ble.const import BLE_SCRIPT_NAME
from aioshelly.block_device import BlockDevice
from aioshelly.common import ConnectionOptions
from aioshelly.const import BLU_TRV_IDENTIFIER, DEFAULT_COAP_PORT, RPC_GENERATIONS
from aioshelly.exceptions import (
    DeviceConnectionError,
    InvalidAuthError,
    MacAddressMismatchError,
    RpcCallError,
)
from aioshelly.rpc_device import RpcDevice, bluetooth_mac_from_primary_mac
import probatio

from homeassistant.components.bluetooth import async_remove_scanner
from homeassistant.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from homeassistant.helpers.typing import ConfigType

from .const import (
    BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID,
    BLOCK_EXPECTED_SLEEP_PERIOD,
    BLOCK_WRONG_SLEEP_PERIOD,
    CONF_BLE_SCANNER_MODE,
    CONF_COAP_PORT,
    CONF_SLEEP_PERIOD,
    DEPRECATED_FIRMWARE_ISSUE_ID,
    DOMAIN,
    FIRMWARE_UNSUPPORTED_ISSUE_ID,
    LOGGER,
    MODELS_WITH_WRONG_SLEEP_PERIOD,
    OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID,
    PUSH_UPDATE_ISSUE_ID,
    BLEScannerMode,
)
from .coordinator import (
    ShellyBlockCoordinator,
    ShellyBluTrvUpdateCoordinator,
    ShellyConfigEntry,
    ShellyEntryData,
    ShellyRestCoordinator,
    ShellyRpcCoordinator,
    ShellyRpcPollingCoordinator,
)
from .repairs import (
    async_create_issue_unsupported_firmware,
    async_manage_ble_scanner_firmware_unsupported_issue,
    async_manage_blu_trv_multiple_gateways_issues,
    async_manage_deprecated_firmware_issue,
    async_manage_ir_raw_receive_disabled_issue,
    async_manage_open_wifi_ap_issue,
    async_manage_outbound_websocket_incorrectly_enabled_issue,
    async_manage_rtsp_disabled_issue,
)
from .services import async_setup_services
from .utils import (
    async_claim_blu_trv_devices,
    async_migrate_rpc_ircode_unique_ids,
    async_migrate_rpc_sensor_description_unique_ids,
    async_migrate_rpc_virtual_components_unique_ids,
    get_coap_context,
    get_device_entry_gen,
    get_http_port,
    get_rpc_key_instances,
    get_rpc_scripts_event_types,
    get_ws_context,
    is_rpc_ble_scanner_supported,
    remove_empty_sub_devices,
)
from .views import StorageProxyView

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.EVENT,
    Platform.FAN,
    Platform.INFRARED,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.UPDATE,
    Platform.VALVE,
]
BLOCK_SLEEPING_PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]
RPC_SLEEPING_PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.UPDATE,
]
UNSUPPORTED_FIRMWARE_PLATFORMS: Final = [Platform.UPDATE]

COAP_SCHEMA: Final = probatio.Schema(
    {
        probatio.Optional(CONF_COAP_PORT, default=DEFAULT_COAP_PORT): probatio.Port(),
    }
)
CONFIG_SCHEMA: Final = probatio.Schema(
    {DOMAIN: COAP_SCHEMA}, extra=probatio.ALLOW_EXTRA
)

# Max time to wait at startup for a BLE proxy to register its scanner.
STARTUP_SCANNER_WAIT: Final = 3.0


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Shelly component."""
    if (conf := config.get(DOMAIN)) is not None:
        # Uses legacy hass.data[DOMAIN] pattern
        # pylint: disable-next=home-assistant-use-runtime-data
        hass.data[DOMAIN] = {CONF_COAP_PORT: conf[CONF_COAP_PORT]}

    async_setup_services(hass)
    hass.http.register_view(StorageProxyView(hass))

    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ShellyConfigEntry) -> None:
    """Migrate old config entries."""

    if entry.minor_version < 3:
        # One-time flip of explicit Active scanning to Auto so existing
        # installs get the new battery-friendly default; Passive stays
        # Passive because users picked it deliberately.
        options = dict(entry.options)
        if options.get(CONF_BLE_SCANNER_MODE) == BLEScannerMode.ACTIVE:
            options[CONF_BLE_SCANNER_MODE] = BLEScannerMode.AUTO
        hass.config_entries.async_update_entry(entry, options=options, minor_version=3)


async def async_setup_entry(hass: HomeAssistant, entry: ShellyConfigEntry) -> None:
    """Set up Shelly from a config entry."""
    entry.runtime_data = ShellyEntryData([])

    # The custom component for Shelly devices uses shelly domain as well as core
    # integration. If the user removes the custom component but doesn't remove the
    # config entry, core integration will try to configure that config entry with an
    # error. The config entry data for this custom component doesn't contain host
    # value, so if host isn't present, config entry will not be configured.
    if not entry.data.get(CONF_HOST):
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="custom_integration_entry",
            translation_placeholders={"title": entry.title},
        )

    if get_device_entry_gen(entry) in RPC_GENERATIONS:
        await _async_setup_rpc_entry(hass, entry)
        return

    await _async_setup_block_entry(hass, entry)


async def _async_setup_block_entry(
    hass: HomeAssistant, entry: ShellyConfigEntry
) -> None:
    """Set up Shelly block based device from a config entry."""
    options = ConnectionOptions(
        entry.data[CONF_HOST],
        entry.data.get(CONF_USERNAME),
        entry.data.get(CONF_PASSWORD),
        device_mac=entry.unique_id,
    )

    coap_context = await get_coap_context(hass)

    device = await BlockDevice.create(
        async_get_clientsession(hass),
        coap_context,
        options,
    )

    dev_reg = dr.async_get(hass)
    device_entry = None
    if entry.unique_id is not None:
        device_entry = dev_reg.async_get_device_by_connection(
            (CONNECTION_NETWORK_MAC, entry.unique_id), entry.entry_id
        )

    sleep_period = entry.data.get(CONF_SLEEP_PERIOD)
    runtime_data = entry.runtime_data
    runtime_data.platforms = BLOCK_SLEEPING_PLATFORMS

    # Some old firmware have a wrong sleep period hardcoded value.
    # Following code block will force the right value for affected devices
    if (
        sleep_period == BLOCK_WRONG_SLEEP_PERIOD
        and entry.data[CONF_MODEL] in MODELS_WITH_WRONG_SLEEP_PERIOD
    ):
        LOGGER.warning(
            "Updating stored sleep period for %s: from %s to %s",
            entry.title,
            sleep_period,
            BLOCK_EXPECTED_SLEEP_PERIOD,
        )
        data = {**entry.data}
        data[CONF_SLEEP_PERIOD] = sleep_period = BLOCK_EXPECTED_SLEEP_PERIOD
        hass.config_entries.async_update_entry(entry, data=data)

    if sleep_period == 0:
        # Not a sleeping device, finish setup
        LOGGER.debug("Setting up online block device %s", entry.title)
        runtime_data.platforms = PLATFORMS
        try:
            await device.initialize()
        except (DeviceConnectionError, MacAddressMismatchError) as err:
            await device.shutdown()
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="device_communication_error",
                translation_placeholders={"device": entry.title},
            ) from err
        except InvalidAuthError as err:
            await device.shutdown()
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_error",
                translation_placeholders={"device": entry.title},
            ) from err

        runtime_data.block = ShellyBlockCoordinator(hass, entry, device)
        runtime_data.block.async_setup()
        runtime_data.rest = ShellyRestCoordinator(hass, device, entry)
        if not device.firmware_supported:
            # Keep polling even without enabled entities to detect a firmware update
            entry.async_on_unload(
                runtime_data.rest.async_add_listener(
                    runtime_data.rest.async_reload_on_supported_firmware
                )
            )
            runtime_data.unsupported_firmware = True
            runtime_data.platforms = UNSUPPORTED_FIRMWARE_PLATFORMS
            await hass.config_entries.async_forward_entry_setups(
                entry, runtime_data.platforms
            )
            async_create_issue_unsupported_firmware(hass, entry, is_fixable=True)
            return
        await hass.config_entries.async_forward_entry_setups(
            entry, runtime_data.platforms
        )
        remove_empty_sub_devices(hass, entry)
    elif (
        sleep_period is None
        or device_entry is None
        or not er.async_entries_for_device(er.async_get(hass), device_entry.id)
    ):
        # Need to get sleep info or first time sleeping device setup, wait for device
        # If there are no entities for the device, it means we added the device, but
        # Home Assistant was restarted before the device was online. In this case we
        # cannot restore the entities, so we need to wait for the device to be online.
        LOGGER.debug(
            "Setup for device %s will resume when device is online", entry.title
        )
        runtime_data.block = ShellyBlockCoordinator(hass, entry, device)
        runtime_data.block.async_setup(runtime_data.platforms)
    else:
        # Restore sensors for sleeping device
        LOGGER.debug("Setting up offline block device %s", entry.title)
        runtime_data.block = ShellyBlockCoordinator(hass, entry, device)
        runtime_data.block.async_setup()
        await hass.config_entries.async_forward_entry_setups(
            entry, runtime_data.platforms
        )

    ir.async_delete_issue(
        hass, DOMAIN, FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=entry.unique_id)
    )


async def _async_setup_rpc_entry(hass: HomeAssistant, entry: ShellyConfigEntry) -> None:
    """Set up Shelly RPC based device from a config entry."""
    options = ConnectionOptions(
        entry.data[CONF_HOST],
        entry.data.get(CONF_USERNAME),
        entry.data.get(CONF_PASSWORD),
        device_mac=entry.unique_id,
        port=get_http_port(entry.data),
        verify_ssl=entry.data.get(CONF_VERIFY_SSL, False),
    )

    ws_context = await get_ws_context(hass)

    device = await RpcDevice.create(
        async_get_clientsession(hass),
        ws_context,
        options,
    )

    dev_reg = dr.async_get(hass)
    device_entry = None
    if entry.unique_id is not None:
        device_entry = dev_reg.async_get_device_by_connection(
            (CONNECTION_NETWORK_MAC, entry.unique_id), entry.entry_id
        )

    sleep_period = entry.data.get(CONF_SLEEP_PERIOD)
    runtime_data = entry.runtime_data
    runtime_data.platforms = RPC_SLEEPING_PLATFORMS

    await er.async_migrate_entries(
        hass,
        entry.entry_id,
        async_migrate_rpc_sensor_description_unique_ids,
    )

    if sleep_period == 0:
        # Not a sleeping device, finish setup
        LOGGER.debug("Setting up online RPC device %s", entry.title)
        runtime_data.platforms = PLATFORMS
        try:
            await device.initialize()
            if not device.firmware_supported:
                runtime_data.unsupported_firmware = True
                runtime_data.platforms = UNSUPPORTED_FIRMWARE_PLATFORMS
                runtime_data.rpc = ShellyRpcCoordinator(hass, entry, device)
                runtime_data.rpc.async_setup()
                runtime_data.rpc_poll = ShellyRpcPollingCoordinator(hass, entry, device)
                await hass.config_entries.async_forward_entry_setups(
                    entry, runtime_data.platforms
                )
                async_create_issue_unsupported_firmware(hass, entry, is_fixable=True)
                return
            runtime_data.rpc_zigbee_firmware = device.zigbee_firmware
            runtime_data.rpc_supports_scripts = await device.supports_scripts()
            if runtime_data.rpc_supports_scripts:
                runtime_data.rpc_script_events = await get_rpc_scripts_event_types(
                    device, ignore_scripts=[BLE_SCRIPT_NAME]
                )
            if get_rpc_key_instances(device.status, "ledstrip"):
                runtime_data.rpc_ledstrip_effects = await device.ledstrip_list_effects()
                runtime_data.rpc_ledstrip_palettes = (
                    await device.ledstrip_list_palettes()
                )
        except (DeviceConnectionError, MacAddressMismatchError, RpcCallError) as err:
            await device.shutdown()
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="device_communication_error",
                translation_placeholders={"device": entry.title},
            ) from err
        except InvalidAuthError as err:
            await device.shutdown()
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_error",
                translation_placeholders={"device": entry.title},
            ) from err

        await er.async_migrate_entries(
            hass,
            entry.entry_id,
            partial(async_migrate_rpc_virtual_components_unique_ids, device.config),
        )
        await er.async_migrate_entries(
            hass,
            entry.entry_id,
            partial(async_migrate_rpc_ircode_unique_ids, device.status),
        )

        runtime_data.rpc = ShellyRpcCoordinator(hass, entry, device)
        runtime_data.rpc.async_setup()
        blu_trv_blockers = async_claim_blu_trv_devices(hass, device, entry)
        runtime_data.rpc_blu_trv_skipped_keys = set(blu_trv_blockers)
        async_manage_blu_trv_multiple_gateways_issues(
            hass, entry, device.config, blu_trv_blockers
        )

        if (
            is_rpc_ble_scanner_supported(entry)
            and entry.options.get(CONF_BLE_SCANNER_MODE, BLEScannerMode.DISABLED)
            != BLEScannerMode.DISABLED
        ):
            # Wait for the proxy to register its scanner before finishing setup.
            try:
                async with asyncio.timeout(STARTUP_SCANNER_WAIT):
                    await runtime_data.rpc.ble_scanner_setup_done.wait()
            except TimeoutError:
                LOGGER.debug(
                    "%s: Timed out waiting for BLE scanner to register", entry.title
                )

        runtime_data.rpc_poll = ShellyRpcPollingCoordinator(hass, entry, device)
        if (
            set(get_rpc_key_instances(device.status, BLU_TRV_IDENTIFIER))
            - runtime_data.rpc_blu_trv_skipped_keys
        ):
            runtime_data.rpc_blu_trv_update = ShellyBluTrvUpdateCoordinator(
                hass, entry, device
            )
            # Checking the firmware repository reaches out to the internet, so it must
            # not hold up setup; the update entities pick the result up when it lands.
            entry.async_create_background_task(
                hass,
                runtime_data.rpc_blu_trv_update.async_refresh(),
                "blu trv firmware check",
            )
        await hass.config_entries.async_forward_entry_setups(
            entry, runtime_data.platforms
        )
        async_manage_deprecated_firmware_issue(hass, entry)
        async_manage_ble_scanner_firmware_unsupported_issue(
            hass,
            entry,
        )
        async_manage_outbound_websocket_incorrectly_enabled_issue(
            hass,
            entry,
        )
        async_manage_open_wifi_ap_issue(hass, entry)
        async_manage_rtsp_disabled_issue(hass, entry)
        async_manage_ir_raw_receive_disabled_issue(hass, entry)
        remove_empty_sub_devices(hass, entry)
    elif (
        sleep_period is None
        or device_entry is None
        or not er.async_entries_for_device(er.async_get(hass), device_entry.id)
    ):
        # Need to get sleep info or first time sleeping device setup, wait for device
        # If there are no entities for the device, it means we added the device, but
        # Home Assistant was restarted before the device was online. In this case we
        # cannot restore the entities, so we need to wait for the device to be online.
        LOGGER.debug(
            "Setup for device %s will resume when device is online", entry.title
        )
        runtime_data.rpc = ShellyRpcCoordinator(hass, entry, device)
        runtime_data.rpc.async_setup(runtime_data.platforms)
        # Try to connect to the device, if we reached here from config flow
        # and user woke up the device when adding it, we can continue setup
        # otherwise we will wait for the device to wake up
        if sleep_period:
            await runtime_data.rpc.async_device_online("setup")
    else:
        # Restore sensors for sleeping device
        LOGGER.debug("Setting up offline RPC device %s", entry.title)
        runtime_data.rpc = ShellyRpcCoordinator(hass, entry, device)
        runtime_data.rpc.async_setup()
        await hass.config_entries.async_forward_entry_setups(
            entry, runtime_data.platforms
        )

    ir.async_delete_issue(
        hass, DOMAIN, FIRMWARE_UNSUPPORTED_ISSUE_ID.format(unique=entry.unique_id)
    )


async def async_unload_entry(hass: HomeAssistant, entry: ShellyConfigEntry) -> None:
    """Unload a config entry."""
    # delete push update issue if it exists
    LOGGER.debug(
        "Deleting issue %s", PUSH_UPDATE_ISSUE_ID.format(unique=entry.unique_id)
    )
    ir.async_delete_issue(
        hass, DOMAIN, PUSH_UPDATE_ISSUE_ID.format(unique=entry.unique_id)
    )

    runtime_data = entry.runtime_data

    if runtime_data.rpc:
        await runtime_data.rpc.shutdown()

    if runtime_data.block:
        await runtime_data.block.shutdown()

    await hass.config_entries.async_unload_platforms_or_raise(
        entry, runtime_data.platforms
    )


async def async_remove_entry(hass: HomeAssistant, entry: ShellyConfigEntry) -> None:
    """Remove a config entry."""
    # Issues raised before they were linked to the entry outlive it otherwise
    for issue_id in (
        BLE_SCANNER_FIRMWARE_UNSUPPORTED_ISSUE_ID,
        DEPRECATED_FIRMWARE_ISSUE_ID,
        OUTBOUND_WEBSOCKET_INCORRECTLY_ENABLED_ISSUE_ID,
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id.format(unique=entry.unique_id))
    if get_device_entry_gen(entry) in RPC_GENERATIONS and (
        mac_address := entry.unique_id
    ):
        source = dr.format_mac(bluetooth_mac_from_primary_mac(mac_address)).upper()
        async_remove_scanner(hass, source)
