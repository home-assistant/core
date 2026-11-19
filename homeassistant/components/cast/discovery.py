"""Deal with Cast discovery."""

import logging
import threading
from typing import TYPE_CHECKING, override

import pychromecast.discovery
import pychromecast.models

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import dispatcher_send

from .const import (
    CONF_KNOWN_HOSTS,
    INTERNAL_DISCOVERY_RUNNING_KEY,
    SIGNAL_CAST_DISCOVERED,
    SIGNAL_CAST_REMOVED,
)
from .helpers import ChromecastInfo, ChromeCastZeroconf

if TYPE_CHECKING:
    from . import CastConfigEntry

_LOGGER = logging.getLogger(__name__)


def discover_chromecast(
    hass: HomeAssistant,
    cast_info: pychromecast.models.CastInfo,
    config_entry: CastConfigEntry,
) -> None:
    """Discover a Chromecast."""

    info = ChromecastInfo(
        cast_info=cast_info,
    )

    if info.uuid is None:
        _LOGGER.error("Discovered chromecast without uuid %s", info)
        return

    info = info.fill_out_missing_chromecast_info(hass, config_entry)
    _LOGGER.debug("Discovered new or updated chromecast %s", info)

    dispatcher_send(hass, SIGNAL_CAST_DISCOVERED, info)


def _remove_chromecast(hass: HomeAssistant, info: ChromecastInfo) -> None:
    # Removed chromecast
    _LOGGER.debug("Removed chromecast %s", info)

    dispatcher_send(hass, SIGNAL_CAST_REMOVED, info)


def setup_internal_discovery(
    hass: HomeAssistant, config_entry: CastConfigEntry
) -> None:
    """Set up the pychromecast internal discovery."""
    if INTERNAL_DISCOVERY_RUNNING_KEY not in hass.data:
        hass.data[INTERNAL_DISCOVERY_RUNNING_KEY] = threading.Lock()

    if not hass.data[INTERNAL_DISCOVERY_RUNNING_KEY].acquire(blocking=False):
        # Internal discovery is already running
        return

    class CastListener(pychromecast.discovery.AbstractCastListener):
        """Listener for discovering chromecasts."""

        @override
        def add_cast(self, uuid, _):
            """Handle zeroconf discovery of a new chromecast."""
            discover_chromecast(hass, browser.devices[uuid], config_entry)

        @override
        def update_cast(self, uuid, _):
            """Handle zeroconf discovery of an updated chromecast."""
            discover_chromecast(hass, browser.devices[uuid], config_entry)

        @override
        def remove_cast(self, uuid, service, cast_info):
            """Handle zeroconf discovery of a removed chromecast."""
            _remove_chromecast(
                hass,
                ChromecastInfo(
                    cast_info=cast_info,
                ),
            )

    _LOGGER.debug("Starting internal pychromecast discovery")
    browser = pychromecast.discovery.CastBrowser(
        CastListener(),
        ChromeCastZeroconf.get_zeroconf(),
        config_entry.data.get(CONF_KNOWN_HOSTS),
    )
    config_entry.runtime_data.browser = browser
    browser.start_discovery()


async def async_stop_discovery(
    hass: HomeAssistant, config_entry: CastConfigEntry
) -> None:
    """Stop internal discovery and release the lock so a later setup can start it."""
    runtime_data = config_entry.runtime_data
    if (browser := runtime_data.browser) is None:
        # Discovery was not started by this config entry
        return

    runtime_data.browser = None
    _LOGGER.debug("Stopping internal pychromecast discovery")
    await hass.async_add_executor_job(browser.stop_discovery)
    hass.data[INTERNAL_DISCOVERY_RUNNING_KEY].release()


async def config_entry_updated(
    hass: HomeAssistant, config_entry: CastConfigEntry
) -> None:
    """Handle config entry being updated."""
    if browser := config_entry.runtime_data.browser:
        browser.host_browser.update_hosts(config_entry.data.get(CONF_KNOWN_HOSTS))
