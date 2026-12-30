"""Update helpers for Supervisor."""

from datetime import datetime, timedelta
from functools import partial
import logging

from aiohasupervisor import (
    SupervisorBadRequestError,
    SupervisorConnectionError,
    SupervisorError,
)
from aiohasupervisor.models import (
    HomeAssistantUpdateOptions,
    Job,
    OSUpdate,
    StoreAddonUpdate,
    SupervisorState,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import (
    DATA_QUEUED_CORE_UPDATE,
    DATA_QUEUED_CORE_UPDATE_RUNNING,
    MAIN_COORDINATOR,
)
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
    client = get_supervisor_client(hass)
    try:
        state = (await client.info()).state
        jobs = (await client.jobs.info()).jobs
    except SupervisorConnectionError, SupervisorBadRequestError:
        # Supervisor answers every request with a bad request while it stops
        return True
    except SupervisorError:
        # The update request reports what is wrong
        return False
    return state == SupervisorState.STARTUP or any(
        job.name == "supervisor_update" and job.done is False for job in jobs
    )


@callback
def _async_update_entities(hass: HomeAssistant) -> None:
    """Make the Core update entity show if an update is queued."""
    if coordinator := hass.data.get(MAIN_COORDINATOR):
        coordinator.async_update_listeners()


@callback
def _async_drop_queued_core_update(hass: HomeAssistant, reason: str) -> None:
    """Drop the queued Core update."""
    cancel_expiry = hass.data.pop(DATA_QUEUED_CORE_UPDATE)[0]
    cancel_expiry()
    _LOGGER.error("The queued Home Assistant Core update is dropped: %s", reason)
    _async_update_entities(hass)


@callback
def _async_expire_queued_core_update(hass: HomeAssistant, _now: datetime) -> None:
    """Drop the queued Core update, because Supervisor did not start in time."""
    _async_drop_queued_core_update(hass, "Supervisor did not start in time")


@callback
def async_supervisor_update_job_changed(hass: HomeAssistant, job: Job) -> None:
    """Drop the queued Core update when the update of Supervisor failed."""
    # Supervisor does not restart then, and rejects Core updates until it is updated
    if job.done and job.errors and DATA_QUEUED_CORE_UPDATE in hass.data:
        _async_drop_queued_core_update(hass, "the update of Supervisor failed")


async def update_core(hass: HomeAssistant, version: str | None, backup: bool) -> None:
    """Update core.

    Supervisor cannot update Core while it updates itself or restarts. The
    update is then queued, and it starts when Supervisor has started.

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

    if (queued := hass.data.pop(DATA_QUEUED_CORE_UPDATE, None)) is None:
        await _async_update_core(hass, version, backup)
        return

    queued[0]()
    hass.data[DATA_QUEUED_CORE_UPDATE_RUNNING] = True
    try:
        await _async_update_core(hass, version, backup)
    finally:
        hass.data.pop(DATA_QUEUED_CORE_UPDATE_RUNNING, None)
        _async_update_entities(hass)


async def _async_update_core(
    hass: HomeAssistant, version: str | None, backup: bool
) -> None:
    """Make a backup if requested, and update Core."""
    client = get_supervisor_client(hass)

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
