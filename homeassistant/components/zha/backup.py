"""Backup platform for the ZHA integration."""

import asyncio
import logging

from homeassistant.core import HomeAssistant

from .helpers import get_zha_gateway

_LOGGER = logging.getLogger(__name__)

# Bounds reading the network state from the coordinator, the backup waits for
# all pre-backup actions before it starts. Coordinators connected over the
# network can take around a minute.
COORDINATOR_BACKUP_TIMEOUT = 120


async def async_pre_backup(hass: HomeAssistant) -> None:
    """Perform operations before a backup starts."""
    _LOGGER.debug("Performing coordinator backup")

    try:
        zha_gateway = get_zha_gateway(hass)
    except ValueError:
        # If ZHA config is in `configuration.yaml` and ZHA is not set up, do nothing
        _LOGGER.warning("No ZHA gateway exists, skipping coordinator backup")
        return

    backup_timeout = asyncio.timeout(COORDINATOR_BACKUP_TIMEOUT)
    try:
        async with backup_timeout:
            await zha_gateway.application_controller.backups.create_backup(
                load_devices=True
            )
    except TimeoutError:
        if not backup_timeout.expired():
            # A command to the coordinator timed out, fail like other radio errors
            raise
        _LOGGER.warning(
            "Coordinator backup did not finish within %s seconds, "
            "the backup will contain the most recent earlier coordinator backup",
            COORDINATOR_BACKUP_TIMEOUT,
        )


async def async_post_backup(hass: HomeAssistant) -> None:
    """Perform operations after a backup finishes."""
