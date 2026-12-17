"""Update helpers for Supervisor."""

import asyncio
from collections.abc import Callable

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import (
    HomeAssistantUpdateOptions,
    OSUpdate,
    StoreAddonUpdate,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DOMAIN, MAIN_COORDINATOR, SIGNAL_SUPERVISOR_RESTARTED
from .handler import get_supervisor_client

_SUPERVISOR_RESTART_TIMEOUT = 180


async def update_addon(
    hass: HomeAssistant,
    addon: str,
    backup: bool,
    addon_name: str | None,
    installed_version: str | None,
) -> None:
    """Update an addon.

    Optionally make a backup before updating.
    """
    client = get_supervisor_client(hass)

    if backup:
        from .backup import backup_addon_before_update  # noqa: PLC0415

        await backup_addon_before_update(hass, addon, addon_name, installed_version)

    try:
        await client.store.update_addon(addon, StoreAddonUpdate(backup=False))
    except SupervisorError as err:
        raise HomeAssistantError(
            f"Error updating {addon_name or addon}: {err}"
        ) from err


async def _async_update_supervisor(
    hass: HomeAssistant, can_install: Callable[[], bool] | None
) -> None:
    """Wait for Supervisor to restart and refresh its data after an update."""
    client = get_supervisor_client(hass)
    info = await client.supervisor.info()
    if not info.update_available or (can_install is not None and not can_install()):
        return

    # The update request returns before Supervisor restarts.
    started = asyncio.Event()

    @callback
    def supervisor_restarted() -> None:
        started.set()

    unsubscribe = async_dispatcher_connect(
        hass, SIGNAL_SUPERVISOR_RESTARTED, supervisor_restarted
    )
    try:
        await client.supervisor.update()
        async with asyncio.timeout(_SUPERVISOR_RESTART_TIMEOUT):
            await started.wait()
    finally:
        unsubscribe()

    coordinator = hass.data[MAIN_COORDINATOR]
    updated = (
        coordinator.data.supervisor
        if coordinator.last_update_success
        else await client.supervisor.info()
    )
    if updated.version == info.version or updated.update_available:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="supervisor_update_incomplete"
        )


async def async_prepare_core_update(
    hass: HomeAssistant,
    backup: bool,
    *,
    can_install: Callable[[], bool] | None = None,
) -> None:
    """Create the requested backup and install any pending Supervisor update."""
    if backup:
        from .backup import backup_core_before_update  # noqa: PLC0415

        await backup_core_before_update(hass)

    try:
        await _async_update_supervisor(hass, can_install)
    except (SupervisorError, TimeoutError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="supervisor_update_incomplete",
        ) from err


async def async_install_core_update(hass: HomeAssistant, version: str | None) -> None:
    """Start the Core install after preparation and any scheduling checks."""
    client = get_supervisor_client(hass)
    try:
        await client.homeassistant.update(
            HomeAssistantUpdateOptions(version=version, backup=False)
        )
    except SupervisorError as err:
        raise HomeAssistantError(f"Error updating Home Assistant Core: {err}") from err


async def update_core(hass: HomeAssistant, version: str | None, backup: bool) -> None:
    """Install a user-requested Core update."""
    await async_prepare_core_update(hass, backup)
    await async_install_core_update(hass, version)


async def update_os(hass: HomeAssistant, version: str | None, backup: bool) -> None:
    """Update OS.

    Optionally make a core backup before updating.
    """
    client = get_supervisor_client(hass)

    if backup:
        from .backup import backup_core_before_update  # noqa: PLC0415

        await backup_core_before_update(hass)

    try:
        await client.os.update(OSUpdate(version=version))
    except SupervisorError as err:
        raise HomeAssistantError(
            f"Error updating Home Assistant Operating System: {err}"
        ) from err
