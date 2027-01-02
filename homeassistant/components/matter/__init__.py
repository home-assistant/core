"""The Matter integration."""

import asyncio
from typing import TYPE_CHECKING

from aiohasupervisor.models import InterfaceMethod
from chip.clusters import Objects as clusters
from matter_server.client import MatterClient
from matter_server.client.exceptions import (
    CannotConnect,
    InvalidServerVersion,
    NotConnected,
    ServerVersionTooNew,
    ServerVersionTooOld,
)
from matter_server.common.errors import MatterError, NodeNotExists
from yarl import URL

from homeassistant.components.hassio import (
    AddonError,
    AddonManager,
    AddonState,
    SupervisorError,
    get_supervisor_client,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_URL, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.typing import ConfigType

from .adapter import MatterAdapter
from .addon import get_addon_manager
from .api import async_register_api
from .const import (
    CONF_INTEGRATION_CREATED_ADDON,
    CONF_USE_ADDON,
    DOMAIN,
    ID_TYPE_SERIAL,
    LOGGER,
)
from .discovery import SUPPORTED_PLATFORMS
from .helpers import (
    MatterConfigEntry,
    MatterEntryData,
    get_matter,
    get_node_from_device_entry,
    node_from_ha_device_id,
)
from .llm_api import async_register_llm_api
from .models import MatterDeviceInfo
from .services import async_setup_services

if TYPE_CHECKING:
    from matter_ble_proxy import MatterBleProxy

CONNECT_TIMEOUT = 10
LISTEN_READY_TIMEOUT = 30
BLE_PROXY_CONNECT_TIMEOUT = 10

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@callback
def get_matter_device_info(
    hass: HomeAssistant, device_id: str
) -> MatterDeviceInfo | None:
    """Return Matter device info or None if device does not exist."""
    if (
        not hass.config_entries.async_loaded_entries(DOMAIN)
        or not (node := node_from_ha_device_id(hass, device_id))
        or (device_info := node.device_info) is None
    ):
        return None

    return MatterDeviceInfo(
        unique_id=device_info.uniqueID or "",
        vendor_id=hex(device_info.vendorID),
        product_id=hex(device_info.productID),
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Matter integration services and LLM API."""
    async_setup_services(hass)
    async_register_llm_api(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: MatterConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1 and entry.minor_version < 2:
        _async_migrate_eve_temperature_offset(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=2)
    if entry.version == 1 and entry.minor_version < 3:
        _async_migrate_eve_trv_child_lock(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=3)
    if entry.version == 1 and entry.minor_version < 4:
        _async_migrate_serial_number_identifiers(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=4)


async def async_setup_entry(hass: HomeAssistant, entry: MatterConfigEntry) -> None:
    """Set up Matter from a config entry."""
    if use_addon := entry.data.get(CONF_USE_ADDON):
        await _async_ensure_addon_running(hass, entry)

    matter_client = MatterClient(entry.data[CONF_URL], async_get_clientsession(hass))
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await matter_client.connect()
    except (CannotConnect, TimeoutError) as err:
        raise ConfigEntryNotReady("Failed to connect to matter server") from err
    except InvalidServerVersion as err:
        if isinstance(err, ServerVersionTooOld):
            if use_addon:
                addon_manager = _get_addon_manager(hass)
                addon_manager.async_schedule_update_addon(catch_error=True)
            else:
                async_create_issue(
                    hass,
                    DOMAIN,
                    "server_version_version_too_old",
                    config_entry_id=entry.entry_id,
                    is_fixable=False,
                    severity=IssueSeverity.ERROR,
                    translation_key="server_version_version_too_old",
                )
        elif isinstance(err, ServerVersionTooNew):
            async_create_issue(
                hass,
                DOMAIN,
                "server_version_version_too_new",
                config_entry_id=entry.entry_id,
                is_fixable=False,
                severity=IssueSeverity.ERROR,
                translation_key="server_version_version_too_new",
            )
        raise ConfigEntryNotReady(f"Invalid server version: {err}") from err

    except Exception as err:
        # pylint: disable-next=home-assistant-log-and-raise
        LOGGER.exception("Failed to connect to matter server")
        raise ConfigEntryNotReady(
            "Unknown error connecting to the Matter server"
        ) from err

    async_delete_issue(hass, DOMAIN, "server_version_version_too_old")
    async_delete_issue(hass, DOMAIN, "server_version_version_too_new")

    await _async_check_ipv6_enabled(hass, entry)

    ble_proxy: MatterBleProxy | None = None

    async def on_hass_stop(event: Event) -> None:
        """Handle incoming stop event from Home Assistant."""
        if ble_proxy is not None:
            try:
                await ble_proxy.disconnect()
            except Exception:  # noqa: BLE001
                LOGGER.exception(
                    "Failed to disconnect BLE proxy during Home Assistant stop"
                )
        await matter_client.disconnect()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_hass_stop)
    )

    async_register_api(hass)

    # launch the matter client listen task in the background
    # use the init_ready event to wait until initialization is done
    init_ready = asyncio.Event()
    listen_task = asyncio.create_task(
        _client_listen(hass, entry, matter_client, init_ready)
    )

    try:
        async with asyncio.timeout(LISTEN_READY_TIMEOUT):
            await init_ready.wait()
    except TimeoutError as err:
        listen_task.cancel()
        raise ConfigEntryNotReady("Matter client not ready") from err

    # Set default fabric
    try:
        await matter_client.set_default_fabric_label(
            hass.config.location_name or "Home"
        )
    except (NotConnected, MatterError) as err:
        listen_task.cancel()
        raise ConfigEntryNotReady("Failed to set default fabric label") from err

    # create an intermediate layer (adapter) which keeps track of the nodes
    # and discovery of platform entities from the node attributes
    matter = MatterAdapter(hass, matter_client, entry)

    # Gate on `ble_proxy_enabled`, not `bluetooth_enabled`: the latter is also true
    # when the server uses a local BLE adapter, where no `/ble` endpoint exists.
    # Importing `.ble_proxy` lazily here avoids pulling `matter_ble_proxy` + `bleak`
    # into every Matter setup when the server has BLE proxy disabled.
    server_info = matter_client.server_info
    if server_info and server_info.ble_proxy_enabled:
        if "bluetooth" not in hass.config.components:
            LOGGER.warning(
                "Matter server reports BLE proxy support but Home Assistant's "
                "bluetooth integration is not loaded; BLE proxy will not be used"
            )
        elif (ble_proxy_url := _derive_ble_proxy_url(entry.data[CONF_URL])) is None:
            LOGGER.warning(
                "Could not derive BLE proxy endpoint from %s; BLE proxy will not be used",
                entry.data[CONF_URL],
            )
        else:
            from .ble_proxy import create_matter_ble_proxy  # noqa: PLC0415

            LOGGER.debug("Matter server reports BLE available, connecting BLE proxy")
            ble_proxy = create_matter_ble_proxy(hass, ble_proxy_url)
            try:
                async with asyncio.timeout(BLE_PROXY_CONNECT_TIMEOUT):
                    await ble_proxy.connect()
            except (TimeoutError, ConnectionError, OSError) as err:
                LOGGER.warning(
                    "Failed to connect BLE proxy - BLE commissioning may not work: %s",
                    err,
                )
                ble_proxy = None
            except Exception:  # noqa: BLE001
                LOGGER.exception("Unexpected error connecting BLE proxy")
                ble_proxy = None

    entry.runtime_data = MatterEntryData(matter, listen_task, ble_proxy)

    setup_error: BaseException | None = None
    try:
        await hass.config_entries.async_forward_entry_setups(entry, SUPPORTED_PLATFORMS)
        await matter.setup_nodes()
    except Exception as err:  # noqa: BLE001
        # Platform/node setup raised. Cancel the listen task so the cleanup
        # block below tears down the matter client and BLE proxy alongside
        # the partially-loaded platforms, then surfaces this error.
        listen_task.cancel()
        setup_error = err
    else:
        if listen_task.done() and (listen_err := listen_task.exception()) is not None:
            setup_error = listen_err

    if setup_error is None:
        return

    await hass.config_entries.async_unload_platforms(entry, SUPPORTED_PLATFORMS)
    try:
        if ble_proxy is not None:
            try:
                await ble_proxy.disconnect()
            except Exception:  # noqa: BLE001
                LOGGER.exception("Failed to disconnect BLE proxy during setup abort")
        await matter_client.disconnect()
    finally:
        raise ConfigEntryNotReady(setup_error) from setup_error


@callback
def _async_migrate_eve_temperature_offset(
    hass: HomeAssistant, entry: MatterConfigEntry
) -> None:
    """Merge legacy EveTemperatureOffset entities into the generic TemperatureOffset entity.

    The vendor-specific Eve schema was dropped once the cluster_revision split
    made its bounds identical to the generic schema, so entities discovered
    under the old key are renamed instead of orphaned.
    """
    attr = clusters.Thermostat.Attributes.LocalTemperatureCalibration
    old_suffix = f"-EveTemperatureOffset-{attr.cluster_id}-{attr.attribute_id}"
    new_suffix = f"-TemperatureOffset-{attr.cluster_id}-{attr.attribute_id}"
    entity_registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if not reg_entry.unique_id.endswith(old_suffix):
            continue
        new_unique_id = reg_entry.unique_id.removesuffix(old_suffix) + new_suffix
        # A stale generic entity can exist if the vendor-gated Eve schema was
        # skipped during an earlier discovery; the Eve entity is the live one.
        if conflict_entity_id := entity_registry.async_get_entity_id(
            reg_entry.domain, DOMAIN, new_unique_id
        ):
            entity_registry.async_remove(conflict_entity_id)
        entity_registry.async_update_entity(
            reg_entry.entity_id, new_unique_id=new_unique_id
        )


@callback
def _async_migrate_eve_trv_child_lock(
    hass: HomeAssistant, entry: MatterConfigEntry
) -> None:
    """Rename the EveTrvChildLock key in unique IDs to ThermostatKeypadLockout."""
    attr = clusters.ThermostatUserInterfaceConfiguration.Attributes.KeypadLockout
    old_suffix = f"-EveTrvChildLock-{attr.cluster_id}-{attr.attribute_id}"
    new_suffix = f"-ThermostatKeypadLockout-{attr.cluster_id}-{attr.attribute_id}"
    entity_registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if reg_entry.unique_id.endswith(old_suffix):
            entity_registry.async_update_entity(
                reg_entry.entity_id,
                new_unique_id=reg_entry.unique_id.removesuffix(old_suffix) + new_suffix,
            )


@callback
def _async_migrate_serial_number_identifiers(
    hass: HomeAssistant, entry: MatterConfigEntry
) -> None:
    """Remove the serial number identifiers, which merged nodes sharing a serial."""
    device_registry = dr.async_get(hass)
    prefix = f"{ID_TYPE_SERIAL}_"
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        serial_identifiers = {
            (domain, value)
            for domain, value in device.identifiers
            if domain == DOMAIN and value.startswith(prefix)
        }
        if serial_identifiers:
            device_registry.async_update_device(
                device.id, new_identifiers=device.identifiers - serial_identifiers
            )


def _derive_ble_proxy_url(matter_ws_url: str) -> str | None:
    """Derive the `/ble` endpoint URL by swapping the trailing `/ws` path segment.

    Uses real URL parsing so hostnames containing `ws` aren't corrupted. Returns
    `None` when the path does not match the expected `/ws` shape, so callers can
    skip BLE proxy setup instead of probing a wrong endpoint.
    """
    parsed = URL(matter_ws_url)
    path = parsed.path.rstrip("/")
    if path.endswith("/ws"):
        new_path = f"{path[:-3]}/ble"
    elif not path:
        new_path = "/ble"
    else:
        return None
    return str(parsed.with_path(new_path))


async def _async_check_ipv6_enabled(
    hass: HomeAssistant, entry: MatterConfigEntry
) -> None:
    """Raise a repair issue when IPv6 is disabled in Supervisor network settings.

    Matter relies on IPv6 to communicate with devices. On Supervised/HAOS
    installations the host network IPv6 method can be disabled per interface,
    which silently breaks Matter, so we surface a repair pointing the user at
    the network settings.
    """
    if not is_hassio(hass):
        return

    client = get_supervisor_client(hass)
    try:
        network_info = await client.network.info()
    except SupervisorError as err:
        LOGGER.debug("Failed to fetch Supervisor network info: %s", err)
        return

    connected_interfaces = [
        interface
        for interface in network_info.interfaces
        if interface.enabled and interface.connected
    ]
    # Without a connected interface we can't tell whether IPv6 is disabled or
    # the network is simply not up yet, so avoid raising a false repair.
    if not connected_interfaces:
        return

    if any(
        interface.ipv6 is not None
        and interface.ipv6.method is not InterfaceMethod.DISABLED
        for interface in connected_interfaces
    ):
        async_delete_issue(hass, DOMAIN, "ipv6_disabled")
        return

    async_create_issue(
        hass,
        DOMAIN,
        "ipv6_disabled",
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=IssueSeverity.WARNING,
        translation_key="ipv6_disabled",
        learn_more_url="homeassistant://config/network",
    )


async def _client_listen(
    hass: HomeAssistant,
    entry: MatterConfigEntry,
    matter_client: MatterClient,
    init_ready: asyncio.Event,
) -> None:
    """Listen with the client."""
    try:
        await matter_client.start_listening(init_ready)
    except MatterError as err:
        if entry.state is not ConfigEntryState.LOADED:
            raise
        LOGGER.error("Failed to listen: %s", err)
    except Exception as err:
        # We need to guard against unknown exceptions to not crash this task.
        LOGGER.exception("Unexpected exception: %s", err)
        if entry.state is not ConfigEntryState.LOADED:
            raise

    if not hass.is_stopping:
        LOGGER.debug("Disconnected from server. Reloading integration")
        hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))


async def async_unload_entry(hass: HomeAssistant, entry: MatterConfigEntry) -> None:
    """Unload a config entry."""
    try:
        await hass.config_entries.async_unload_platforms_or_raise(
            entry, SUPPORTED_PLATFORMS
        )

        # Disconnect the BLE proxy first so it stops accepting new GATT/BTP
        # traffic before the matter client (which originates that traffic) is
        # torn down.
        if (ble_proxy := entry.runtime_data.ble_proxy) is not None:
            try:
                await ble_proxy.disconnect()
            except Exception:  # noqa: BLE001
                LOGGER.exception("Failed to disconnect BLE proxy during unload")
        entry.runtime_data.listen_task.cancel()
        await entry.runtime_data.adapter.matter_client.disconnect()
    finally:
        if entry.data.get(CONF_USE_ADDON) and entry.disabled_by:
            addon_manager: AddonManager = get_addon_manager(hass)
            LOGGER.debug("Stopping Matter Server add-on")
            try:
                await addon_manager.async_stop_addon()
            except AddonError as err:
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="addon_stop_failed",
                ) from err


async def async_remove_entry(hass: HomeAssistant, entry: MatterConfigEntry) -> None:
    """Config entry is being removed."""

    if not entry.data.get(CONF_INTEGRATION_CREATED_ADDON):
        return

    addon_manager: AddonManager = get_addon_manager(hass)
    try:
        await addon_manager.async_stop_addon()
    except AddonError as err:
        LOGGER.error(err)
        return
    try:
        await addon_manager.async_create_backup()
    except AddonError as err:
        LOGGER.error(err)
        return
    try:
        await addon_manager.async_uninstall_addon()
    except AddonError as err:
        LOGGER.error(err)


def _remove_via_devices(
    hass: HomeAssistant, config_entry: MatterConfigEntry, device_entry: dr.DeviceEntry
) -> None:
    """Remove all via devices associated with a device."""
    device_registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(device_registry, config_entry.entry_id)
    for device in devices:
        if device.via_device_id == device_entry.id:
            device_registry.async_remove_device(device.id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    if isinstance(device_entry, dr.ChildDeviceEntry):
        # Only an orphaned child device, whose endpoint is gone, can be removed.
        return get_node_from_device_entry(hass, device_entry) is None
    node = get_node_from_device_entry(hass, device_entry)

    if node is None:
        # In case this was a bridge
        _remove_via_devices(hass, config_entry, device_entry)
        # Always allow users to remove orphan devices
        return True

    if device_entry.via_device_id:
        # Do not allow to delete devices that exposed via bridge.
        return False

    matter = get_matter(hass)
    try:
        await matter.matter_client.remove_node(node.node_id)
    except NodeNotExists:
        # Ignore if the server has already removed the node.
        LOGGER.debug("Node %s didn't exist on the Matter server", node.node_id)
    finally:
        # Make sure potentially orphan devices of a bridge are removed too.
        if node.is_bridge_device:
            _remove_via_devices(hass, config_entry, device_entry)

    return True


async def _async_ensure_addon_running(
    hass: HomeAssistant, entry: MatterConfigEntry
) -> None:
    """Ensure that Matter Server add-on is installed and running."""
    addon_manager = _get_addon_manager(hass)
    try:
        addon_info = await addon_manager.async_get_addon_info()
    except AddonError as err:
        raise ConfigEntryNotReady(err) from err

    addon_state = addon_info.state

    if addon_state is AddonState.NOT_INSTALLED:
        addon_manager.async_schedule_install_setup_addon(
            addon_info.options,
            catch_error=True,
        )
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="addon_not_installed",
        )

    if addon_state is AddonState.NOT_RUNNING:
        addon_manager.async_schedule_start_addon(catch_error=True)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="addon_not_running",
        )


@callback
def _get_addon_manager(hass: HomeAssistant) -> AddonManager:
    """Ensure that Matter Server add-on is updated and running.

    May only be used as part of async_setup_entry above.
    """
    addon_manager: AddonManager = get_addon_manager(hass)
    if addon_manager.task_in_progress():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="addon_not_ready",
        )
    return addon_manager
