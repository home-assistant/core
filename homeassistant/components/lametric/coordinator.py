"""DataUpdateCoordinator for the LaMatric integration."""

from typing import override

from demetriek import (
    App,
    Device,
    LaMetricAuthenticationError,
    LaMetricDevice,
    LaMetricError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST
from homeassistant.core import HomeAssistant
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
        try:
            self.apps = await self.lametric.apps()
        except LaMetricError as ex:
            if self.apps_available is not False:
                LOGGER.info("The apps of the LaMetric device are unavailable: %s", ex)
            self.apps_available = False
            return

        if self.apps_available is False:
            LOGGER.info("The apps of the LaMetric device are available again")
        self.apps_available = True
