"""The Google Wifi integration coordinator."""

from datetime import timedelta
from typing import TYPE_CHECKING, override

from googlewifiapi import GoogleWifiAPI, GoogleWifiStatus
from googlewifiapi.exception import (
    GoogleWifiConnectionError,
    GoogleWifiDataValidationError,
    GoogleWifiException,
    GoogleWifiHttpError,
    GoogleWifiInvalidHostError,
    GoogleWifiResponseError,
    GoogleWifiTimeoutError,
)

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, LOGGER

if TYPE_CHECKING:
    from . import GoogleWifiConfigEntry


class GoogleWifiCoordinator(DataUpdateCoordinator[GoogleWifiStatus]):
    """Coordinates entities for the Google Wifi integration."""

    # pyrefly: ignore[bad-override-mutable-attribute]
    config_entry: GoogleWifiConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: GoogleWifiConfigEntry,
        api: GoogleWifiAPI,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=30),
        )
        self.api = api

    @override
    async def _async_update_data(self) -> GoogleWifiStatus:
        """Fetch data from the API."""
        host = self.config_entry.data[CONF_HOST]
        try:
            return await self.api.async_update()
        except GoogleWifiInvalidHostError as err:
            # The stored host cannot be requested. Retrying will not succeed.
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="invalid_host",
                translation_placeholders={"host": host},
            ) from err
        except GoogleWifiTimeoutError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="timeout",
                translation_placeholders={"host": host},
            ) from err
        except GoogleWifiConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="unreachable",
                translation_placeholders={"host": host},
            ) from err
        except GoogleWifiHttpError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="http_error",
                translation_placeholders={"host": host, "status": str(err.status)},
            ) from err
        except (GoogleWifiResponseError, GoogleWifiDataValidationError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_response",
                translation_placeholders={"host": host},
            ) from err
        except GoogleWifiException as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="unknown",
                translation_placeholders={"host": host},
            ) from err
