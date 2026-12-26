"""DataUpdateCoordinator for the LaMatric integration."""

import asyncio
from typing import override

from demetriek import (
    App,
    AppWidget,
    Device,
    LaMetricAuthenticationError,
    LaMetricDevice,
    LaMetricError,
    with_visible_widget,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, LOGGER, SCAN_INTERVAL

type LaMetricConfigEntry = ConfigEntry[LaMetricDataUpdateCoordinator]


class LaMetricDataUpdateCoordinator(DataUpdateCoordinator[Device]):
    """The LaMetric Data Update Coordinator."""

    config_entry: LaMetricConfigEntry

    def __init__(self, hass: HomeAssistant, entry: LaMetricConfigEntry) -> None:
        """Initialize the LaMatric coordinator."""
        self.lametric = LaMetricDevice(
            host=entry.data[CONF_HOST],
            api_key=entry.data[CONF_API_KEY],
            session=async_get_clientsession(hass),
        )
        # The installed apps, keyed by package name. Fetched apart from the
        # device, so a failure only makes the app select unavailable.
        self.apps: dict[str, App] = {}
        # None until the apps are first fetched.
        self.apps_available: bool | None = None
        # Changes of the app on screen go one at a time, so one answering
        # late does not show its app over the one changed to after it.
        self.apps_lock = asyncio.Lock()
        # Counts the app changes, so a poll that started before one can tell.
        self._apps_changes = 0

        super().__init__(
            hass, LOGGER, config_entry=entry, name=DOMAIN, update_interval=SCAN_INTERVAL
        )

    @override
    async def _async_update_data(self) -> Device:
        """Fetch device information of the LaMetric device."""
        try:
            device = await self.lametric.device()
        except LaMetricAuthenticationError as err:
            raise ConfigEntryAuthFailed from err
        except LaMetricError as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(ex)},
            ) from ex

        # Like its screensaver, the SKY is not known to support apps.
        if device.model != "sa5":
            await self._async_update_apps()

        return device

    async def _async_update_apps(self) -> None:
        """Fetch the installed apps of the LaMetric device."""
        changes = self._apps_changes
        try:
            apps = await self.lametric.apps()
        except LaMetricError as ex:
            if self.apps_available is not False:
                LOGGER.info("The apps of the LaMetric device are unavailable: %s", ex)
            self.apps_available = False
            return

        # The apps were read before an app change, so they show the app before.
        if changes != self._apps_changes:
            return

        self.apps = apps
        if self.apps_available is False:
            LOGGER.info("The apps of the LaMetric device are available again")
        self.apps_available = True

    @callback
    def async_set_visible_widget(self, widget: AppWidget) -> None:
        """Show the widget the device switched to, ahead of it reporting so."""
        self.apps = with_visible_widget(self.apps, widget)
        self._apps_changes += 1
