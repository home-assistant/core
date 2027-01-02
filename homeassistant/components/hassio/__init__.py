"""Support for Hass.io."""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import aclosing
from functools import partial
import logging
import os
import struct
from typing import Any

from aiohasupervisor import SupervisorBadRequestError, SupervisorError
from aiohasupervisor.models import (
    GreenOptions,
    HomeAssistantOptions,
    LogsOptions,
    SupervisorOptions,
    YellowOptions,
)
from awesomeversion import AwesomeVersion

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.models import User
from homeassistant.components import frontend, network
from homeassistant.components.homeassistant import async_set_stop_handler
from homeassistant.components.http.const import DATA_SUPERVISOR_USER
from homeassistant.components.onboarding import async_is_onboarded
from homeassistant.components.system_log import async_register_log_reader
from homeassistant.config_entries import SOURCE_SYSTEM, ConfigEntry
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE, HASSIO_USER_NAME, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    discovery_flow,
    issue_registry as ir,
    system_state,
)
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.issue_registry import IssueSeverity
from homeassistant.helpers.typing import ConfigType

# config_flow, diagnostics, system_health, and entity platforms are imported to
# ensure other dependencies that wait for hassio are not waiting
# for hassio to import its platforms
# backup is pre-imported to ensure that the backup integration does not load
# it from the event loop
from . import (  # noqa: F401
    backup,
    binary_sensor,
    config_flow,
    diagnostics,
    sensor,
    switch,
    system_health,
    update,
)
from .addon_manager import AddonError, AddonInfo, AddonManager, AddonState
from .addon_panel import async_setup_addon_panel, async_setup_addon_panel_coordinator
from .auth import async_setup_auth_view
from .auto_update import AutoUpdateManager
from .config import HassioConfigStore, StoredHassioConfig
from .config_entry import async_get_hassio_entry
from .const import (
    ADDONS_COORDINATOR,
    ATTR_DATA,
    ATTR_STARTUP,
    ATTR_UPDATE_KEY,
    ATTR_WS_EVENT,
    DATA_AUTO_UPDATE,
    DATA_KEY_SUPERVISOR_ISSUES,
    DOMAIN,
    ENTRY_DATA_USER,
    ENV_SUPERVISOR,
    ENV_SUPERVISOR_SOCKET,
    ENV_SUPERVISOR_TOKEN,
    EVENT_SUPERVISOR_EVENT,
    EVENT_SUPERVISOR_UPDATE,
    ISSUE_KEY_SYSTEM_REBOOT_REQUIRED,
    ISSUE_MOUNT_MOUNT_FAILED,
    JOBS_COORDINATOR,
    MAIN_COORDINATOR,
    OPTION_ADD_ON_BACKUP_BEFORE_UPDATE,
    OPTION_ADD_ON_BACKUP_RETAIN_COPIES,
    OPTION_CORE_BACKUP_BEFORE_UPDATE,
    SIGNAL_SUPERVISOR_RESTARTED,
    STARTUP_COMPLETE,
    STATS_COORDINATOR,
    UPDATE_KEY_NETWORK,
    UPDATE_KEY_SUPERVISOR,
)
from .coordinator import (
    HassioAddOnDataUpdateCoordinator,
    HassioMainDataUpdateCoordinator,
    HassioStatsDataUpdateCoordinator,
    IssueSubscription,
    IssueSubscriptionEvent,
    SupervisorIssuesCoordinator,
    SupervisorJobsCoordinator,
    get_addons_info,
    get_addons_list,
    get_addons_stats,
    get_core_info,
    get_core_stats,
    get_host_info,
    get_info,
    get_network_info,
    get_os_info,
    get_store,
    get_supervisor_info,
    get_supervisor_stats,
)
from .discovery import async_setup_discovery_view
from .exceptions import HassioNotReadyError
from .handler import (
    async_update_diagnostics,
    get_supervisor_client,
    get_supervisor_connection,
)
from .http import HassIOView
from .ingress import async_setup_ingress_view
from .services import async_setup_services
from .update_helper import async_start_queued_core_update
from .websocket_api import async_load_websocket_api

# Expose the future safe name now so integrations can use it
# All references to addons will eventually be refactored and deprecated
get_apps_list = get_addons_list
__all__ = [
    "DOMAIN",
    "AddonError",
    "AddonInfo",
    "AddonManager",
    "AddonState",
    "GreenOptions",
    "HassioNotReadyError",
    "SupervisorError",
    "YellowOptions",
    "async_check_core_updates",
    "async_update_diagnostics",
    "get_addons_info",
    "get_addons_list",
    "get_addons_stats",
    "get_apps_list",
    "get_core_info",
    "get_core_stats",
    "get_host_info",
    "get_info",
    "get_network_info",
    "get_os_info",
    "get_store",
    "get_supervisor_client",
    "get_supervisor_info",
    "get_supervisor_stats",
]

_LOGGER = logging.getLogger(__name__)

# Seconds to wait for the next log lines, so a stalled journal does not hang the reader
CORE_LOG_READ_TIMEOUT = 30


# If new platforms are added, be sure to import them above
# so we do not make other components that depend on hassio
# wait for the import of the platforms
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH, Platform.UPDATE]

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)

NETWORK_RELOAD_COOLDOWN = 10


DEPRECATION_URL = (
    "https://www.home-assistant.io/blog/2025/05/22/"
    "deprecating-core-and-supervised-installation-methods-and-32-bit-systems/"
)


@callback
def async_check_core_updates(hass: HomeAssistant, version: AwesomeVersion) -> None:
    """Check for updates if Supervisor does not offer this Core version yet."""
    if (coordinator := hass.data.get(MAIN_COORDINATOR)) is None or (
        (latest := coordinator.data.core.version_latest) is not None
        and AwesomeVersion(latest) >= version
    ):
        return
    coordinator.config_entry.async_create_background_task(
        hass, coordinator.async_check_updates(), "Check for Core updates"
    )


def _is_32_bit() -> bool:
    size = struct.calcsize("P")
    return size * 8 == 32


HARDWARE_INTEGRATIONS = {
    "green": "homeassistant_green",
    "odroid-c2": "hardkernel",
    "odroid-c4": "hardkernel",
    "odroid-m1": "hardkernel",
    "odroid-m1s": "hardkernel",
    "odroid-n2": "hardkernel",
    "odroid-xu4": "hardkernel",
    "rpi2": "raspberry_pi",
    "rpi3": "raspberry_pi",
    "rpi3-64": "raspberry_pi",
    "rpi4": "raspberry_pi",
    "rpi4-64": "raspberry_pi",
    "rpi5-64": "raspberry_pi",
    "yellow": "homeassistant_yellow",
}


def hostname_from_addon_slug(addon_slug: str) -> str:
    """Return hostname of add-on."""
    return addon_slug.replace("_", "-")


async def _async_get_or_create_supervisor_user(
    hass: HomeAssistant,
    entry: ConfigEntry | None,
    legacy_user_id: str | None = None,
) -> User:
    """Get or create the Supervisor system user."""
    user: User | None = None

    if entry is not None and (entry_user_id := entry.data.get(ENTRY_DATA_USER)):
        user = await hass.auth.async_get_user(entry_user_id)

    if user is None and legacy_user_id is not None:
        user = await hass.auth.async_get_user(legacy_user_id)

    if user is None:
        # The storage naming the Supervisor user may have been lost. Reuse an
        # existing Supervisor system user instead of creating a duplicate.
        user = next(
            (
                existing
                for existing in await hass.auth.async_get_users()
                if existing.system_generated and existing.name == HASSIO_USER_NAME
            ),
            None,
        )

    if user is None:
        user = await hass.auth.async_create_system_user(
            HASSIO_USER_NAME, group_ids=[GROUP_ID_ADMIN]
        )

    if entry is not None and entry.data.get(ENTRY_DATA_USER) != user.id:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, ENTRY_DATA_USER: user.id},
        )

    # Migrate old Hass.io users to be admin.
    if not user.is_admin:
        await hass.auth.async_update_user(user, group_ids=[GROUP_ID_ADMIN])

    # Migrate old name
    if user.name == "Hass.io":
        await hass.auth.async_update_user(user, name=HASSIO_USER_NAME)

    return user


@callback
def _async_migrate_legacy_options(
    entry: ConfigEntry, legacy_data: StoredHassioConfig
) -> dict[str, bool | int]:
    """Merge legacy update options into entry options during migration.

    While the legacy store exists, it is the source of truth for update options.
    """
    if not (legacy_update_config := legacy_data.get("update_config")):
        return {}

    option_updates: dict[str, bool | int] = {}

    if (
        entry.options.get(OPTION_ADD_ON_BACKUP_BEFORE_UPDATE)
        != legacy_update_config["add_on_backup_before_update"]
    ):
        option_updates[OPTION_ADD_ON_BACKUP_BEFORE_UPDATE] = legacy_update_config[
            "add_on_backup_before_update"
        ]

    if (
        entry.options.get(OPTION_ADD_ON_BACKUP_RETAIN_COPIES)
        != legacy_update_config["add_on_backup_retain_copies"]
    ):
        option_updates[OPTION_ADD_ON_BACKUP_RETAIN_COPIES] = legacy_update_config[
            "add_on_backup_retain_copies"
        ]

    if (
        entry.options.get(OPTION_CORE_BACKUP_BEFORE_UPDATE)
        != legacy_update_config["core_backup_before_update"]
    ):
        option_updates[OPTION_CORE_BACKUP_BEFORE_UPDATE] = legacy_update_config[
            "core_backup_before_update"
        ]

    return option_updates


@callback
def _check_deprecated_setup(hass: HomeAssistant) -> None:
    """Create issues for deprecated installation types and architectures."""
    os_info = get_os_info(hass)
    info = get_info(hass)
    is_haos = info.get("hassos") is not None
    board = os_info.get("board")
    arch = info.get("arch", "unknown")
    unsupported_board = board in {"tinker", "odroid-xu4", "rpi2"}
    unsupported_os_on_board = board in {"rpi3", "rpi4"}
    if is_haos and (unsupported_board or unsupported_os_on_board):
        issue_id = "deprecated_os_"
        if unsupported_os_on_board:
            issue_id += "aarch64"
        elif unsupported_board:
            issue_id += "armv7"
        ir.async_create_issue(
            hass,
            "homeassistant",
            issue_id,
            learn_more_url=DEPRECATION_URL,
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key=issue_id,
            translation_placeholders={
                "installation_guide": "https://www.home-assistant.io/installation/",
            },
        )
    bit32 = _is_32_bit()
    deprecated_architecture = bit32 and not (
        unsupported_board or unsupported_os_on_board
    )
    if not is_haos or deprecated_architecture:
        issue_id = "deprecated"
        if not is_haos:
            issue_id += "_method"
        if deprecated_architecture:
            issue_id += "_architecture"
        ir.async_create_issue(
            hass,
            "homeassistant",
            issue_id,
            learn_more_url=DEPRECATION_URL,
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key=issue_id,
            translation_placeholders={
                "installation_type": "OS" if is_haos else "Supervised",
                "arch": arch,
            },
        )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Hass.io component."""
    missing_env: str | None = None
    if not os.environ.get(ENV_SUPERVISOR):
        missing_env = ENV_SUPERVISOR
    elif not os.environ.get(ENV_SUPERVISOR_SOCKET) and not os.environ.get(
        ENV_SUPERVISOR_TOKEN
    ):
        missing_env = f"{ENV_SUPERVISOR_SOCKET} or {ENV_SUPERVISOR_TOKEN}"
    if missing_env:
        _LOGGER.error("Missing %s environment variable", missing_env)
        if config_entries := hass.config_entries.async_entries(DOMAIN):
            hass.async_create_task(
                hass.config_entries.async_remove(config_entries[0].entry_id)
            )
        return False

    # The persistent issue of the removed legacy "homeassistant" backup folder,
    # remove when the issue registry cleans up stale persistent issues itself
    ir.async_delete_issue(hass, DOMAIN, "legacy_homeassistant_folder")

    async def _async_read_core_log(lines: int) -> AsyncIterator[str]:
        """Stream the last lines of the log of Home Assistant since it started."""
        client = get_supervisor_client(hass)
        try:
            stream = await client.homeassistant.logs(
                LogsOptions(lines=lines),
                latest=True,
                read_timeout=CORE_LOG_READ_TIMEOUT,
            )
            async with aclosing(stream):
                async for line in stream:
                    yield line
        except SupervisorError as err:
            _LOGGER.debug("Could not read the Home Assistant log: %s", err)

    # Without a log file, Home Assistant only logs to the Supervisor journal
    async_register_log_reader(hass, _async_read_core_log)

    legacy_store = HassioConfigStore(hass)
    legacy_data = await legacy_store.async_load()

    entry = async_get_hassio_entry(hass)

    legacy_user_id: str | None = None
    if legacy_data is not None:
        legacy_user_id = legacy_data.get("hassio_user")

    hass.data[DATA_SUPERVISOR_USER] = await _async_get_or_create_supervisor_user(
        hass, entry, legacy_user_id
    )

    async_load_websocket_api(hass)
    hass.http.register_view(HassIOView(get_supervisor_connection(hass)))
    async_setup_services(hass)
    async_setup_discovery_view(hass)
    async_setup_auth_view(hass)
    async_setup_ingress_view(hass)
    async_setup_addon_panel(hass)
    frontend.async_register_built_in_panel(hass, "app")

    if entry is None:
        # Create the config entry directly instead of via the discovery flow
        # helper, which defers flow creation until Home Assistant has started.
        # All Supervisor data is fetched by the entry's coordinators, so on
        # first boot deferring would leave system info unavailable during
        # onboarding and race listeners of the started event.
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_SYSTEM}, data={}
            ),
            "hassio system config entry flow",
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""
    # Deprecated in 2026.8: remove this legacy store migration path after the
    # deprecation window for .storage/hassio has elapsed.
    legacy_store = HassioConfigStore(hass)
    remove_legacy_store: bool = False
    if (legacy_data := await legacy_store.async_load()) is not None:
        option_updates = _async_migrate_legacy_options(entry, legacy_data)

        if option_updates:
            hass.config_entries.async_update_entry(
                entry,
                options={**entry.options, **option_updates},
            )

        remove_legacy_store = True

    # Async setup runs first unconditionally and always populates this field
    user = hass.data[DATA_SUPERVISOR_USER]
    if entry.data.get(ENTRY_DATA_USER) != user.id:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, ENTRY_DATA_USER: user.id},
        )

    supervisor_client = get_supervisor_client(hass)

    try:
        await supervisor_client.supervisor.ping()
    except SupervisorError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="supervisor_not_connected",
        ) from err

    # During onboarding, Supervisor may be out of date. Attempt an update now
    # so that core loads against an up-to-date Supervisor. A
    # SupervisorBadRequestError means there is no update available, proceed
    # normally. No exception means an update was triggered and we must wait for
    # it to complete. Any other SupervisorError means something unexpected went
    # wrong and we cannot proceed right now.
    if not async_is_onboarded(hass):
        try:
            await supervisor_client.supervisor.update()
        except SupervisorBadRequestError:
            pass  # No update available, proceed normally.
        except SupervisorError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="supervisor_not_connected",
            ) from err
        else:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="supervisor_update_pending",
            )

    # Supervisor authenticates through its dedicated Unix socket.
    for refresh_token in list(user.refresh_tokens.values()):
        hass.auth.async_remove_refresh_token(refresh_token)

    # Set up coordinators — these can raise ConfigEntryNotReady.
    # Register listeners only after all refreshes succeed to avoid accumulation
    # across retries.
    dev_reg = dr.async_get(hass)

    coordinator = HassioMainDataUpdateCoordinator(hass, entry, dev_reg)
    await coordinator.async_config_entry_first_refresh()
    hass.data[MAIN_COORDINATOR] = coordinator
    entry.async_on_unload(async_setup_addon_panel_coordinator(hass, coordinator))

    jobs_coordinator = SupervisorJobsCoordinator(hass, entry)
    await jobs_coordinator.async_config_entry_first_refresh()
    hass.data[JOBS_COORDINATOR] = jobs_coordinator

    addon_coordinator = HassioAddOnDataUpdateCoordinator(hass, entry, dev_reg)
    await addon_coordinator.async_config_entry_first_refresh()
    hass.data[ADDONS_COORDINATOR] = addon_coordinator

    stats_coordinator = HassioStatsDataUpdateCoordinator(hass, entry)
    await stats_coordinator.async_config_entry_first_refresh()
    hass.data[STATS_COORDINATOR] = stats_coordinator

    issues_coordinator = SupervisorIssuesCoordinator(hass, entry)
    hass.data[DATA_KEY_SUPERVISOR_ISSUES] = issues_coordinator

    auto_update = AutoUpdateManager(hass, entry, coordinator)
    await auto_update.async_setup()
    hass.data[DATA_AUTO_UPDATE] = auto_update

    @callback
    def _refresh_main_coordinator_on_mount_issue(_: IssueSubscriptionEvent) -> None:
        coordinator.config_entry.async_create_task(hass, coordinator.async_refresh())

    entry.async_on_unload(
        issues_coordinator.subscribe(
            IssueSubscription(
                event_callback=_refresh_main_coordinator_on_mount_issue,
                key=ISSUE_MOUNT_MOUNT_FAILED,
            )
        )
    )

    @callback
    def _mirror_host_reboot_required(_: IssueSubscriptionEvent) -> None:
        system_state.async_set_host_reboot_required(
            hass,
            any(
                issue.key == ISSUE_KEY_SYSTEM_REBOOT_REQUIRED
                for issue in issues_coordinator.issues
            ),
        )

    entry.async_on_unload(
        issues_coordinator.subscribe(
            IssueSubscription(
                event_callback=_mirror_host_reboot_required,
                key=ISSUE_KEY_SYSTEM_REBOOT_REQUIRED,
            )
        )
    )

    network_reload_debouncer = Debouncer[Coroutine[Any, Any, None]](
        hass,
        _LOGGER,
        cooldown=NETWORK_RELOAD_COOLDOWN,
        immediate=True,
        function=partial(network.async_reload_adapters, hass),
        background=True,
    )
    entry.async_on_unload(network_reload_debouncer.async_shutdown)

    async def _async_handle_supervisor_event(event: dict[str, Any]) -> None:
        """Handle Supervisor network and startup events."""
        if event.get(ATTR_WS_EVENT) != EVENT_SUPERVISOR_UPDATE:
            return

        if event.get(ATTR_UPDATE_KEY) == UPDATE_KEY_NETWORK:
            network_reload_debouncer.async_schedule_call()
        elif (
            event.get(ATTR_UPDATE_KEY) == UPDATE_KEY_SUPERVISOR
            and event.get(ATTR_DATA, {}).get(ATTR_STARTUP) == STARTUP_COMPLETE
        ):
            async_start_queued_core_update(hass)
            await asyncio.gather(
                coordinator.async_refresh_without_reload(),
                jobs_coordinator.async_refresh(),
            )
            async_dispatcher_send(hass, SIGNAL_SUPERVISOR_RESTARTED)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, EVENT_SUPERVISOR_EVENT, _async_handle_supervisor_event
        )
    )

    async def _async_stop(hass: HomeAssistant, restart: bool) -> None:
        """Stop or restart home assistant."""
        if restart:
            await supervisor_client.homeassistant.restart()
        else:
            await supervisor_client.homeassistant.stop()

    # Install a custom handler for the homeassistant.restart / stop services,
    # and restore the default one when this entry unloads.
    async_set_stop_handler(hass, _async_stop)
    entry.async_on_unload(partial(async_set_stop_handler, hass))

    last_timezone = None
    last_country = None

    async def push_config(_: Event | None) -> None:
        """Push core config to Hass.io."""
        nonlocal last_timezone
        nonlocal last_country

        new_timezone = hass.config.time_zone
        new_country = hass.config.country

        if new_timezone != last_timezone or new_country != last_country:
            last_timezone = new_timezone
            last_country = new_country

            try:
                await supervisor_client.supervisor.set_options(
                    SupervisorOptions(timezone=new_timezone, country=new_country)
                )
            except SupervisorError as err:
                _LOGGER.warning("Failed to update Supervisor options: %s", err)

    entry.async_on_unload(hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, push_config))

    async def update_hass_api() -> None:
        """Update Home Assistant API data on Hass.io."""
        # hass.config.api is always set here: hassio depends on http, and the
        # http integration assigns hass.config.api during its async_setup.
        assert hass.config.api is not None
        options = HomeAssistantOptions(
            ssl=hass.config.api.use_ssl,
            port=hass.config.api.port,
            refresh_token=None,
        )

        try:
            await supervisor_client.homeassistant.set_options(options)
        except SupervisorError as err:
            _LOGGER.warning(
                "Failed to update Home Assistant options in Supervisor: %s", err
            )

    # Push initial config to Supervisor and refresh issues state
    await asyncio.gather(
        update_hass_api(),
        push_config(None),
        issues_coordinator.async_refresh(),
    )

    # Setup hardware integration for the detected board type
    # This is done after the initial data refresh to ensure that
    # the board info is available.
    os_info = get_os_info(hass)
    if (board := os_info.get("board")) is not None and (
        hw_integration := HARDWARE_INTEGRATIONS.get(board)
    ) is not None:
        discovery_flow.async_create_flow(
            hass, hw_integration, context={"source": SOURCE_SYSTEM}, data={}
        )

    # Check for deprecated setup and create issues if needed.
    # This is done after the initial data refresh to ensure that
    # the info needed is available.
    _check_deprecated_setup(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # If everything else has succeeded, remove the legacy store if it exists. This is done last to
    # avoid removing it before it has been moved to the config entry and persisted to disk.
    if remove_legacy_store:
        await legacy_store.async_remove()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    try:
        await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    finally:
        # Pop coordinators and entry-level data
        hass.data.pop(MAIN_COORDINATOR, None)
        hass.data.pop(ADDONS_COORDINATOR, None)
        hass.data.pop(STATS_COORDINATOR, None)
        hass.data.pop(JOBS_COORDINATOR, None)
        hass.data.pop(DATA_KEY_SUPERVISOR_ISSUES, None)
        hass.data.pop(DATA_AUTO_UPDATE, None)
