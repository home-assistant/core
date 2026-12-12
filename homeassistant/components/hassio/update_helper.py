"""Update helpers for Supervisor."""

from datetime import datetime, timedelta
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
from homeassistant.util.hass_dict import HassKey

from .const import JOBS_COORDINATOR
from .handler import get_supervisor_client

_LOGGER = logging.getLogger(__name__)

# How long a queued Core update waits for Supervisor to start
QUEUED_CORE_UPDATE_TIMEOUT = timedelta(minutes=5)

# The queued Core update: when it expires, the version, and the backup setting
DATA_QUEUED_CORE_UPDATE: HassKey[tuple[datetime, str | None, bool]] = HassKey(
    "hassio_queued_core_update"
)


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
    if (jobs_coordinator := hass.data.get(JOBS_COORDINATOR)) and any(
        job.name == "supervisor_update" and job.done is False
        for job in jobs_coordinator.current_jobs
    ):
        return True
    try:
        await get_supervisor_client(hass).supervisor.ping()
    except SupervisorConnectionError:
        return True
    return False


async def update_core(
    hass: HomeAssistant,
    version: str | None,
    backup: bool,
    *,
    queue_if_busy: bool = True,
) -> None:
    """Update core.

    Supervisor cannot update Core while it updates itself or restarts. The
    update is then queued, and it starts when Supervisor has started.

    Optionally make a backup before updating.
    """
    client = get_supervisor_client(hass)

    if queue_if_busy and await _async_supervisor_busy(hass):
        _LOGGER.info("Supervisor is busy, the Home Assistant Core update is queued")
        hass.data[DATA_QUEUED_CORE_UPDATE] = (
            dt_util.utcnow() + QUEUED_CORE_UPDATE_TIMEOUT,
            version,
            backup,
        )
        return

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
