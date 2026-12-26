"""Config flow for the Škoda integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from skoda_public_api.api_layer.exceptions import (
    OpenApiAuthenticationError,
    OpenApiError,
    OpenApiForbiddenError,
    OpenApiRateLimitError,
    OpenApiServerError,
    OpenApiTimeoutError,
    OpenApiVehicleNotFoundError,
)
from skoda_public_api.api_layer.open_api_client import OpenAPIClient
from skoda_public_api.models.vehicle import VehicleResponse

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_SPIN, CONF_VIN, DOMAIN, MYSKODA_URL
from .coordinator import SkodaConfigEntry

_LOGGER = logging.getLogger(__name__)

API_KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

STEP_VEHICLE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_VIN): str,
        probatio.Required(CONF_API_KEY): API_KEY_SELECTOR,
    }
)

STEP_REAUTH_DATA_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_API_KEY): API_KEY_SELECTOR}
)

SPIN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

# The S-PIN is optional: without it only the functions that need it are missing.
STEP_SPIN_DATA_SCHEMA = probatio.Schema({probatio.Optional(CONF_SPIN): SPIN_SELECTOR})

SPIN_LENGTH = 4


def normalize_spin(user_input: Mapping[str, Any]) -> str:
    """Return the S-PIN the user entered, empty when the field was left blank."""
    return str(user_input.get(CONF_SPIN, "")).strip()


def is_valid_spin(spin: str) -> bool:
    """Return whether the text has the format of an S-PIN."""
    return len(spin) == SPIN_LENGTH and spin.isascii() and spin.isdigit()


class SkodaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Škoda."""

    VERSION = 1

    _title: str
    _data: dict[str, str]

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: SkodaConfigEntry) -> SkodaOptionsFlow:
        """Return the options flow."""
        return SkodaOptionsFlow()

    async def _test_credentials(self, vin: str, api_key: str) -> VehicleResponse:
        """Validate credentials and VIN by requesting the vehicle status from OpenAPI."""
        session = async_get_clientsession(self.hass)
        client = OpenAPIClient(api_key=api_key, session=session)
        return await client.get_vehicle(vin)

    async def _async_validate(
        self, vin: str, api_key: str
    ) -> tuple[VehicleResponse | None, str | None]:
        """Validate credentials, returning (response, None) or (None, error_code)."""
        try:
            return await self._test_credentials(vin, api_key), None
        except OpenApiTimeoutError:
            return None, "timeout_connect"
        except OpenApiAuthenticationError:
            return None, "invalid_auth"
        except OpenApiForbiddenError:
            return None, "access_forbidden"
        except OpenApiVehicleNotFoundError:
            return None, "vehicle_not_found"
        except OpenApiRateLimitError:
            return None, "rate_limit_exceeded"
        except OpenApiServerError:
            return None, "cannot_connect"
        except OpenApiError:
            return None, "api_error"
        except Exception:
            _LOGGER.exception("Unexpected error during vehicle verification")
            return None, "unknown"

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step where user provides VIN and API key."""
        errors: dict[str, str] = {}

        if user_input is not None:
            vin = user_input[CONF_VIN].strip().upper()
            api_key = user_input[CONF_API_KEY].strip()

            if len(vin) != 17:
                errors[CONF_VIN] = "invalid_vin_length"
            else:
                await self.async_set_unique_id(vin)
                self._abort_if_unique_id_configured()

                vehicle_response, error = await self._async_validate(vin, api_key)
                if error:
                    errors["base"] = error
                else:
                    title = f"Škoda {vin}"
                    if (
                        vehicle_response
                        and vehicle_response.vehicle
                        and vehicle_response.vehicle.name
                    ):
                        title = f"Škoda {vehicle_response.vehicle.name}"

                    self._title = title
                    self._data = {CONF_VIN: vin, CONF_API_KEY: api_key}
                    if vehicle_response and vehicle_response.requires_spin:
                        return await self.async_step_spin()
                    return self.async_create_entry(title=title, data=self._data)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_VEHICLE_DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "portal_url": MYSKODA_URL,
            },
        )

    async def async_step_spin(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the S-PIN when the vehicle has functions that need it."""
        errors: dict[str, str] = {}

        if user_input is not None:
            spin = normalize_spin(user_input)
            if spin and not is_valid_spin(spin):
                errors[CONF_SPIN] = "invalid_spin"
            else:
                return self.async_create_entry(
                    title=self._title,
                    data=self._data,
                    options={CONF_SPIN: spin} if spin else {},
                )

        return self.async_show_form(
            step_id="spin",
            data_schema=STEP_SPIN_DATA_SCHEMA,
            errors=errors,
            description_placeholders={"name": self._title},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when the stored API key stops working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prompt for a new API key and validate it before saving."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()

            _, error = await self._async_validate(reauth_entry.data[CONF_VIN], api_key)
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_API_KEY: api_key},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "name": reauth_entry.title,
                "portal_url": MYSKODA_URL,
            },
        )


class SkodaOptionsFlow(OptionsFlowWithReload):
    """Add, change or remove the S-PIN of a vehicle."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the S-PIN."""
        entry: SkodaConfigEntry = self.config_entry
        stored_spin: str | None = entry.options.get(CONF_SPIN)

        if stored_spin is None and entry.state is ConfigEntryState.LOADED:
            vehicle_response = entry.runtime_data.coordinator.data.vehicle_response
            # Without the operations it is not known whether the S-PIN is
            # needed, so the form stays available.
            if (
                vehicle_response.supported_operations() is not None
                and not vehicle_response.requires_spin
            ):
                return self.async_abort(reason="spin_not_required")

        errors: dict[str, str] = {}

        if user_input is not None:
            spin = normalize_spin(user_input)
            if spin and not is_valid_spin(spin):
                errors[CONF_SPIN] = "invalid_spin"
            else:
                return self.async_create_entry(data={CONF_SPIN: spin} if spin else {})

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                STEP_SPIN_DATA_SCHEMA, {CONF_SPIN: stored_spin}
            ),
            errors=errors,
            description_placeholders={"name": entry.title},
        )
