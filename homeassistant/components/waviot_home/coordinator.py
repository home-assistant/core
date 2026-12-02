"""Data update coordinator for the WAVIoT HOME integration."""

from typing import Any, override

import aiohttp
from aiowaviot_home import (
    HW_TYPE_LADOGA,
    HW_TYPE_PHOBOS,
    HW_TYPE_WALLHUB,
    HW_TYPE_WBOX,
    WaviotAccount,
    WaviotApiError,
    WaviotAuthError,
    WaviotDevice,
    WaviotSessionExpiredError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, LOGGER, UPDATE_INTERVAL

SUPPORTED_KINDS = (HW_TYPE_PHOBOS, HW_TYPE_WBOX, HW_TYPE_WALLHUB, HW_TYPE_LADOGA)

type WaviotConfigEntry = ConfigEntry[WaviotCoordinator]


class WaviotCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Poll the statuses of all devices of a WAVIoT HOME account."""

    config_entry: WaviotConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: WaviotConfigEntry,
        account: WaviotAccount,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.account = account
        self.devices: list[WaviotDevice] = []

    @override
    async def _async_setup(self) -> None:
        """Fetch the devices of the account once."""
        try:
            devices = await self.account.async_get_devices()
        except (WaviotSessionExpiredError, WaviotAuthError) as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except (WaviotApiError, aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        self.devices = [device for device in devices if device.kind in SUPPORTED_KINDS]

    @override
    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch the statuses of all devices."""
        try:
            return await self.account.async_get_statuses(self.devices)
        except (WaviotSessionExpiredError, WaviotAuthError) as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except WaviotApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
