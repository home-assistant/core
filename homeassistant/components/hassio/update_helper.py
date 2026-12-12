"""Update helpers for Supervisor."""

from datetime import timedelta
import logging

from aiohasupervisor import SupervisorConnectionError, SupervisorError
from aiohasupervisor.models import (
    HomeAssistantUpdateOptions,
    OSUpdate,
    StoreAddonUpdate,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import DATA_QUEUED_CORE_UPDATE
from .handler import get_supervisor_client

_LOGGER = logging.getLogger(__name__)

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


async def update_core(hass: HomeAssistant, version: str | None, backup: bool) -> None:
    """Update core.

    Supervisor cannot update Core while it updates itself or restarts. The
    update is then queued, and it starts when Supervisor has started.

    Optionally make a backup before updating.
    """
    client = get_supervisor_client(hass)

    if await _async_supervisor_busy(hass):
        _LOGGER.info("Supervisor is busy, the Home Assistant Core update is queued")
        now = dt_util.utcnow()
        queued = hass.data.get(DATA_QUEUED_CORE_UPDATE)
        # An update that is queued again keeps its first expiry time
        expires = (
            queued[0]
            if queued and now < queued[0]
            else now + QUEUED_CORE_UPDATE_TIMEOUT
        )
        hass.data[DATA_QUEUED_CORE_UPDATE] = (expires, version, backup)
        return

    hass.data.pop(DATA_QUEUED_CORE_UPDATE, None)

    if backup:
        from .backup import backup_core_before_update  # noqa: PLC0415

        await backup_core_before_update(hass)

    try:
        await client.homeassistant.update(
            HomeAssistantUpdateOptions(version=version, backup=False)
        )
    except SupervisorError as err:
        raise HomeAssistantError(f"Error updating Home Assistant Core: {err}") from err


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
