"""The flume integration."""

from functools import partial

from pyflumeng import FlumeAuthError, FlumeRateLimitError
from requests import Session

from homeassistant.core import HassJob, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS
from .coordinator import (
    FlumeConfigEntry,
    FlumeNotificationDataUpdateCoordinator,
    FlumeRuntimeData,
)
from .services import async_setup_services
from .util import FLUME_ERRORS, create_client

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Flume."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FlumeConfigEntry) -> None:
    """Set up flume from a config entry."""

    http_session = Session()
    entry.async_on_unload(http_session.close)
    try:
        client, devices = await hass.async_add_executor_job(
            partial(create_client, hass, entry.data, http_session, use_saved_token=True)
        )
    except FlumeAuthError as err:
        raise ConfigEntryAuthFailed from err
    except FlumeRateLimitError as err:
        raise ConfigEntryNotReady(retry_after=err.retry_after_seconds) from err
    except FLUME_ERRORS as err:
        raise ConfigEntryNotReady from err

    entry.runtime_data = FlumeRuntimeData(
        devices=devices,
        client=client,
        notifications_coordinator=FlumeNotificationDataUpdateCoordinator(
            hass=hass, config_entry=entry
        ),
    )

    entry.async_on_unload(
        hass.async_add_shutdown_job(HassJob(entry.runtime_data.async_wait_for_polls))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: FlumeConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.async_wait_for_polls()
