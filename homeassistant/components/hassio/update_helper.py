"""Update helpers for Supervisor."""

import asyncio
from collections.abc import Callable
from typing import Any

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import (
    HomeAssistantUpdateOptions,
    OSUpdate,
    StoreAddonUpdate,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import (
    ATTR_DATA,
    ATTR_STARTUP,
    ATTR_UPDATE_KEY,
    ATTR_WS_EVENT,
    DOMAIN,
    EVENT_SUPERVISOR_EVENT,
    EVENT_SUPERVISOR_UPDATE,
    STARTUP_COMPLETE,
    UPDATE_KEY_SUPERVISOR,
)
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
) -> bool:
    """Install a pending Supervisor update and return whether it restarted."""
    client = get_supervisor_client(hass)
    info = await client.supervisor.info()
    if not info.update_available or (can_install is not None and not can_install()):
        return False

    # The update request returns before Supervisor restarts.
    started = asyncio.Event()

    @callback
    def handle_event(event: dict[str, Any]) -> None:
        if (
            event.get(ATTR_WS_EVENT) == EVENT_SUPERVISOR_UPDATE
            and event.get(ATTR_UPDATE_KEY) == UPDATE_KEY_SUPERVISOR
            and event.get(ATTR_DATA, {}).get(ATTR_STARTUP) == STARTUP_COMPLETE
        ):
            started.set()

    unsubscribe = async_dispatcher_connect(hass, EVENT_SUPERVISOR_EVENT, handle_event)
    try:
        await client.supervisor.update()
        async with asyncio.timeout(_SUPERVISOR_RESTART_TIMEOUT):
            await started.wait()
    finally:
        unsubscribe()

    updated = await client.supervisor.info()
    if updated.version == info.version or updated.update_available:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="supervisor_update_incomplete"
        )
    return True


async def async_prepare_core_update(
    hass: HomeAssistant,
    backup: bool,
    *,
    can_install: Callable[[], bool] | None = None,
) -> bool:
    """Prepare the Core update and return whether Supervisor restarted."""
    if backup:
        from .backup import backup_core_before_update  # noqa: PLC0415

        await backup_core_before_update(hass)

    try:
        return await _async_update_supervisor(hass, can_install)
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
