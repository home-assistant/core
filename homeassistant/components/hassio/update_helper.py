"""Update helpers for Supervisor."""

import asyncio
from datetime import datetime, timedelta
from functools import partial
import logging

from aiohasupervisor import SupervisorConnectionError, SupervisorError
from aiohasupervisor.models import (
    HomeAssistantUpdateOptions,
    OSUpdate,
    StoreAddonUpdate,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later
from homeassistant.util.logging import async_create_catching_coro

from .const import (
    DATA_QUEUED_CORE_UPDATE,
    DATA_RESUMED_CORE_UPDATE,
    DOMAIN,
    MAIN_COORDINATOR,
    SIGNAL_SUPERVISOR_RESTARTED,
)
from .handler import get_supervisor_client

_LOGGER = logging.getLogger(__name__)

_SUPERVISOR_RESTART_TIMEOUT = 180
QUEUED_CORE_UPDATE_TIMEOUT = timedelta(minutes=5)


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


async def _async_supervisor_busy(hass: HomeAssistant) -> bool:
    """Return if Supervisor updates itself or restarts."""
    try:
        jobs = (await get_supervisor_client(hass).jobs.info()).jobs
    except SupervisorConnectionError:
        return True
    except SupervisorError:
        # The update request reports what is wrong
        return False
    return any(job.name == "supervisor_update" and job.done is False for job in jobs)


@callback
def _async_update_entities(hass: HomeAssistant) -> None:
    """Make the Core update entity show if an update is queued."""
    if coordinator := hass.data.get(MAIN_COORDINATOR):
        coordinator.async_update_listeners()


@callback
def _async_expire_queued_core_update(hass: HomeAssistant, _now: datetime) -> None:
    """Remove the queued Core update, because Supervisor did not start in time."""
    del hass.data[DATA_QUEUED_CORE_UPDATE]
    _async_update_entities(hass)


async def _async_update_supervisor(hass: HomeAssistant, current_version: str) -> None:
    """Wait for Supervisor to restart and refresh its data after an update."""
    client = get_supervisor_client(hass)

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
    if updated.version == current_version or updated.update_available:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="supervisor_update_incomplete"
        )


async def async_update_supervisor_if_needed(hass: HomeAssistant) -> None:
    """Install any Supervisor update required before Core can update."""
    try:
        info = await get_supervisor_client(hass).supervisor.info()
        if info.update_available:
            await _async_update_supervisor(hass, info.version)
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
    """Update core.

    Supervisor cannot update Core while it updates itself or restarts. The
    update is then queued, and it starts when Supervisor has started. A pending
    Supervisor update is installed first.

    Optionally make a backup before updating.
    """
    if await _async_supervisor_busy(hass):
        _LOGGER.info("Supervisor is busy, the Home Assistant Core update is queued")
        # An update that is queued again keeps its first expiry time
        if queued := hass.data.get(DATA_QUEUED_CORE_UPDATE):
            cancel_expiry = queued[0]
        else:
            cancel_expiry = async_call_later(
                hass,
                QUEUED_CORE_UPDATE_TIMEOUT,
                partial(_async_expire_queued_core_update, hass),
            )
        hass.data[DATA_QUEUED_CORE_UPDATE] = (cancel_expiry, version, backup)
        _async_update_entities(hass)
        return

    if queued := hass.data.pop(DATA_QUEUED_CORE_UPDATE, None):
        queued[0]()
        _async_update_entities(hass)

    if backup:
        from .backup import backup_core_before_update  # noqa: PLC0415

        await backup_core_before_update(hass)

    await async_update_supervisor_if_needed(hass)
    await async_install_core_update(hass, version)


async def _async_resume_core_update(
    hass: HomeAssistant, version: str | None, backup: bool
) -> None:
    """Run a queued Core update and show it as in progress until it ends."""
    hass.data[DATA_RESUMED_CORE_UPDATE] = True
    try:
        await update_core(hass, version, backup)
    finally:
        hass.data.pop(DATA_RESUMED_CORE_UPDATE, None)
        _async_update_entities(hass)


@callback
def async_start_queued_core_update(hass: HomeAssistant) -> None:
    """Start the Core update that waits for Supervisor."""
    if queued := hass.data.get(DATA_QUEUED_CORE_UPDATE):
        hass.async_create_background_task(
            async_create_catching_coro(_async_resume_core_update(hass, *queued[1:])),
            "hassio_update_queued_core",
        )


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
