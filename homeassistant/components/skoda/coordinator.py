"""DataUpdateCoordinator for the Škoda integration."""

from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
import logging
from typing import TYPE_CHECKING, override

from skoda_public_api.api_layer.exceptions import (
    OpenApiAuthenticationError,
    OpenApiError,
    OpenApiForbiddenError,
    OpenApiRateLimitError,
    OpenApiResponseValidationError,
    OpenApiServerError,
    OpenApiTimeoutError,
    OpenApiVehicleNotFoundError,
)
from skoda_public_api.api_layer.open_api_client import OpenAPIClient

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

if TYPE_CHECKING:
    from skoda_public_api.models.vehicle import VehicleResponse

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=5)

_UPDATE_ERRORS: dict[type[OpenApiError], str] = {
    OpenApiForbiddenError: "access_forbidden",
    OpenApiRateLimitError: "update_rate_limit_exceeded",
    OpenApiResponseValidationError: "invalid_response",
    OpenApiServerError: "cannot_connect",
    OpenApiTimeoutError: "update_timeout",
    OpenApiVehicleNotFoundError: "vehicle_not_found",
}


def _update_error_key(err: OpenApiError) -> str:
    """Return the translation key for a failed update.

    The text of the error itself is not used, as it can contain the VIN.
    """
    if err.status_code == HTTPStatus.GATEWAY_TIMEOUT:
        return "vehicle_not_responding"
    if (translation_key := _UPDATE_ERRORS.get(type(err))) is not None:
        return translation_key
    return "update_failed" if err.status_code is None else "update_failed_status"


@dataclass
class SkodaState:
    """Vehicle state model reflecting OpenAPI status."""

    vin: str
    vehicle_response: VehicleResponse


class SkodaUpdateCoordinator(DataUpdateCoordinator[SkodaState]):
    """Central coordinator for fetching and managing vehicle data updates."""

    config_entry: SkodaConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SkodaConfigEntry,
        client: OpenAPIClient,
        vin: str,
    ) -> None:
        """Initialize the Škoda coordinator."""
        self.openapi = client
        self.vin = vin

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{vin[-4:]}",
            update_interval=UPDATE_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> SkodaState:
        """Fetch the latest vehicle state from the API."""
        try:
            vehicle_openapi_resp = await self.openapi.get_vehicle(self.vin)

            return SkodaState(
                vin=self.vin,
                vehicle_response=vehicle_openapi_resp,
            )
        except OpenApiAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except OpenApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=_update_error_key(err),
                translation_placeholders={
                    # The library wraps connection errors in a plain OpenApiError
                    "error_type": type(err.__cause__ or err).__name__,
                    "status_code": str(err.status_code),
                },
            ) from err


@dataclass
class SkodaData:
    """Runtime data stored in ConfigEntry."""

    openapi: OpenAPIClient
    coordinator: SkodaUpdateCoordinator
    vin: str


type SkodaConfigEntry = ConfigEntry[SkodaData]
