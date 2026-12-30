"""Data update coordinator for Zendure devices."""

from typing import override

from zendure import (
    DeviceSnapshot,
    PropertyValue,
    UnsupportedPropertyError,
    ValidationError,
    WriteNotConfirmedError,
    WriteRejectedError,
    ZendureClient,
    ZendureConnectionError,
    ZendureError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, LOGGER, SCAN_INTERVAL

type ZendureConfigEntry = ConfigEntry[ZendureDataUpdateCoordinator]


class ZendureDataUpdateCoordinator(DataUpdateCoordinator[DeviceSnapshot]):
    """Poll one Zendure device over the local network."""

    config_entry: ZendureConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ZendureConfigEntry,
        client: ZendureClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.unique_id}",
            update_interval=SCAN_INTERVAL,
        )
        self.client = client

    @override
    async def _async_update_data(self) -> DeviceSnapshot:
        """Fetch the latest snapshot from the device."""
        try:
            return await self.client.async_refresh()
        except ZendureConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
        except ZendureError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="unknown_error",
            ) from err

    async def async_set(self, key: str, value: PropertyValue) -> None:
        """Write a property and publish the snapshot the device confirmed."""
        try:
            snapshot = await self.client.async_set(key, value)
        except (ValidationError, UnsupportedPropertyError) as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value",
            ) from err
        except WriteRejectedError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_rejected",
            ) from err
        except WriteNotConfirmedError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_not_confirmed",
            ) from err
        except ZendureConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from err
        except ZendureError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unknown_error",
            ) from err
        self.async_set_updated_data(snapshot)
