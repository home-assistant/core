"""Config flow for growatt server integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import growattServer
from growattServer import GrowattV1ApiErrorCode
import probatio
import requests

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_NAME,
    CONF_PASSWORD,
    CONF_REGION,
    CONF_TOKEN,
    CONF_URL,
    CONF_USERNAME,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from .const import (
    ABORT_NO_PLANTS,
    AUTH_API_TOKEN,
    AUTH_PASSWORD,
    CONF_AUTH_TYPE,
    CONF_PLANT_ID,
    DEFAULT_URL,
    DOMAIN,
    ERROR_CANNOT_CONNECT,
    ERROR_INVALID_AUTH,
    LOGIN_INVALID_AUTH_CODE,
    SERVER_URLS_NAMES,
)
from .coordinator import GrowattConfigEntry

_URL_TO_REGION = {v: k for k, v in SERVER_URLS_NAMES.items()}

_LOGGER = logging.getLogger(__name__)


class GrowattServerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow class."""

    VERSION = 1
    MINOR_VERSION = 1

    api: growattServer.GrowattApi

    def __init__(self) -> None:
        """Initialise growatt server flow."""
        self.user_id: str | None = None
        self.data: dict[str, Any] = {}
        self.auth_type: str | None = None
        self.plants: list[dict[str, Any]] = []

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the start of the config flow."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["password_auth", "token_auth"],
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration."""
        return await self._async_step_credentials(
            step_id="reconfigure",
            entry=self._get_reconfigure_entry(),
            user_input=user_input,
        )

    async def async_step_reauth(self, _: Mapping[str, Any]) -> ConfigFlowResult:
        """Handle reauth."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reauth confirmation."""
        return await self._async_step_credentials(
            step_id="reauth_confirm",
            entry=self._get_reauth_entry(),
            user_input=user_input,
        )

    async def _async_step_credentials(
        self,
        step_id: str,
        entry: GrowattConfigEntry,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Handle credential update for both reauth and reconfigure."""
        errors: dict[str, str] = {}

        if user_input is not None:
            auth_type = entry.data.get(CONF_AUTH_TYPE)

            if auth_type == AUTH_PASSWORD:
                server_url = SERVER_URLS_NAMES[user_input[CONF_REGION]]
                api = growattServer.GrowattApi(
                    add_random_user_id=True,
                    agent_identifier=user_input[CONF_USERNAME],
                )
                api.server_url = server_url

                try:
                    login_response = await self.hass.async_add_executor_job(
                        api.login, user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                    )
                except requests.exceptions.RequestException as ex:
                    _LOGGER.debug("Network error during credential update: %s", ex)
                    errors["base"] = ERROR_CANNOT_CONNECT
                except growattServer.GrowattRateLimitError as ex:
                    _LOGGER.debug("Rate limited during credential update: %s", ex)
                    errors["base"] = ERROR_CANNOT_CONNECT
                except (ValueError, KeyError, TypeError, AttributeError) as ex:
                    _LOGGER.debug(
                        "Invalid response format during credential update: %s", ex
                    )
                    errors["base"] = ERROR_CANNOT_CONNECT
                else:
                    if not isinstance(login_response, dict):
                        errors["base"] = ERROR_CANNOT_CONNECT
                    elif login_response.get("success"):
                        return self.async_update_reload_and_abort(
                            entry,
                            data_updates={
                                CONF_USERNAME: user_input[CONF_USERNAME],
                                CONF_PASSWORD: user_input[CONF_PASSWORD],
                                CONF_URL: server_url,
                            },
                        )
                    elif login_response.get("msg") == LOGIN_INVALID_AUTH_CODE:
                        errors["base"] = ERROR_INVALID_AUTH
                    else:
                        errors["base"] = ERROR_CANNOT_CONNECT

            elif auth_type == AUTH_API_TOKEN:
                server_url = SERVER_URLS_NAMES[user_input[CONF_REGION]]
                api = growattServer.OpenApiV1(token=user_input[CONF_TOKEN])
                api.server_url = server_url

                try:
                    await self.hass.async_add_executor_job(api.plant_list)
                except requests.exceptions.RequestException as ex:
                    _LOGGER.debug("Network error during credential update: %s", ex)
                    errors["base"] = ERROR_CANNOT_CONNECT
                except growattServer.GrowattV1ApiError as err:
                    if err.error_code == GrowattV1ApiErrorCode.NO_PRIVILEGE:
                        errors["base"] = ERROR_INVALID_AUTH
                    else:
                        _LOGGER.debug(
                            "Growatt V1 API error during credential"
                            " update: %s (Code: %s)",
                            err.error_msg or str(err),
                            err.error_code,
                        )
                        errors["base"] = ERROR_CANNOT_CONNECT
                except (ValueError, KeyError, TypeError, AttributeError) as ex:
                    _LOGGER.debug(
                        "Invalid response format during credential update: %s", ex
                    )
                    errors["base"] = ERROR_CANNOT_CONNECT
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_TOKEN: user_input[CONF_TOKEN],
                            CONF_URL: server_url,
                        },
                    )

        # Determine the current region key from the stored config value.
        # Legacy entries may store the region key directly; newer entries store the URL.
        stored_url = entry.data.get(CONF_URL, "")
        if stored_url in SERVER_URLS_NAMES:
            current_region = stored_url
        else:
            current_region = _URL_TO_REGION.get(stored_url, DEFAULT_URL)

        auth_type = entry.data.get(CONF_AUTH_TYPE)
        if auth_type == AUTH_PASSWORD:
            data_schema = probatio.Schema(
                {
                    probatio.Required(
                        CONF_USERNAME,
                        default=entry.data.get(CONF_USERNAME),
                    ): str,
                    probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                    probatio.Required(
                        CONF_REGION, default=current_region
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=list(SERVER_URLS_NAMES.keys()),
                            translation_key="region",
                        )
                    ),
                }
            )
        elif auth_type == AUTH_API_TOKEN:
            data_schema = probatio.Schema(
                {
                    probatio.Required(probatio.Secret(CONF_TOKEN)): str,
                    probatio.Required(
                        CONF_REGION, default=current_region
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=list(SERVER_URLS_NAMES.keys()),
                            translation_key="region",
                        )
                    ),
                }
            )
        else:
            return self.async_abort(reason=ERROR_CANNOT_CONNECT)

        if user_input is not None:
            data_schema = self.add_suggested_values_to_schema(
                data_schema,
                {
                    key: value
                    for key, value in user_input.items()
                    if key not in (CONF_PASSWORD, CONF_TOKEN)
                },
            )

        return self.async_show_form(
            step_id=step_id,
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_password_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle username/password authentication."""
        if user_input is None:
            return self._async_show_password_form()

        self.auth_type = AUTH_PASSWORD

        # Traditional username/password authentication
        # Convert region name to URL - guaranteed to exist since probatio.In validates it
        server_url = SERVER_URLS_NAMES[user_input[CONF_REGION]]

        self.api = growattServer.GrowattApi(
            add_random_user_id=True, agent_identifier=user_input[CONF_USERNAME]
        )
        self.api.server_url = server_url

        try:
            login_response = await self.hass.async_add_executor_job(
                self.api.login, user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
            )
        except requests.exceptions.RequestException as ex:
            _LOGGER.error("Network error during Growatt API login: %s", ex)
            return self._async_show_password_form({"base": ERROR_CANNOT_CONNECT})
        except growattServer.GrowattRateLimitError as ex:
            _LOGGER.error("Rate limited during Growatt API login: %s", ex)
            return self._async_show_password_form({"base": ERROR_CANNOT_CONNECT})
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            _LOGGER.error("Invalid response format during login: %s", ex)
            return self._async_show_password_form({"base": ERROR_CANNOT_CONNECT})

        if not login_response.get("success"):
            if login_response.get("msg") == LOGIN_INVALID_AUTH_CODE:
                return self._async_show_password_form({"base": ERROR_INVALID_AUTH})
            _LOGGER.debug(
                "Growatt login failed: %s", login_response.get("msg", "Unknown error")
            )
            return self._async_show_password_form({"base": ERROR_CANNOT_CONNECT})

        self.user_id = login_response["user"]["id"]
        self.data = user_input
        # Store the actual URL, not the region name
        self.data[CONF_URL] = server_url
        self.data[CONF_AUTH_TYPE] = self.auth_type
        return await self.async_step_plant()

    async def async_step_token_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle API token authentication."""
        if user_input is None:
            return self._async_show_token_form()

        self.auth_type = AUTH_API_TOKEN

        # Using token authentication
        # Convert region name to URL - guaranteed to exist since probatio.In validates it
        server_url = SERVER_URLS_NAMES[user_input[CONF_REGION]]

        self.api = growattServer.OpenApiV1(token=user_input[CONF_TOKEN])
        self.api.server_url = server_url

        # Verify token by fetching plant list
        try:
            plant_response = await self.hass.async_add_executor_job(self.api.plant_list)
            self.plants = plant_response.get("plants", [])
        except requests.exceptions.RequestException as ex:
            _LOGGER.error("Network error during Growatt V1 API plant list: %s", ex)
            return self._async_show_token_form({"base": ERROR_CANNOT_CONNECT})
        except growattServer.GrowattV1ApiError as e:
            _LOGGER.error(
                "Growatt V1 API error: %s (Code: %s)",
                e.error_msg or str(e),
                e.error_code,
            )
            if e.error_code == GrowattV1ApiErrorCode.NO_PRIVILEGE:
                return self._async_show_token_form({"base": ERROR_INVALID_AUTH})
            return self._async_show_token_form({"base": ERROR_CANNOT_CONNECT})
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            _LOGGER.error(
                "Invalid response format during Growatt V1 API plant list: %s", ex
            )
            return self._async_show_token_form({"base": ERROR_CANNOT_CONNECT})
        self.data = user_input
        # Store the actual URL, not the region name
        self.data[CONF_URL] = server_url
        self.data[CONF_AUTH_TYPE] = self.auth_type
        return await self.async_step_plant()

    @callback
    def _async_show_password_form(
        self, errors: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the username/password form to the user."""
        data_schema = probatio.Schema(
            {
                probatio.Required(CONF_USERNAME): str,
                probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
                probatio.Required(CONF_REGION, default=DEFAULT_URL): SelectSelector(
                    SelectSelectorConfig(
                        options=list(SERVER_URLS_NAMES.keys()),
                        translation_key="region",
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="password_auth", data_schema=data_schema, errors=errors
        )

    @callback
    def _async_show_token_form(
        self, errors: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the API token form to the user."""
        data_schema = probatio.Schema(
            {
                probatio.Required(probatio.Secret(CONF_TOKEN)): str,
                probatio.Required(CONF_REGION, default=DEFAULT_URL): SelectSelector(
                    SelectSelectorConfig(
                        options=list(SERVER_URLS_NAMES.keys()),
                        translation_key="region",
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="token_auth",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_plant(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle adding a "plant" to Home Assistant."""
        if self.auth_type == AUTH_API_TOKEN:
            # Using V1 API with token
            if not self.plants:
                return self.async_abort(reason=ABORT_NO_PLANTS)

            # Create dictionary of plant_id -> name
            plant_dict = {
                str(plant["plant_id"]): plant.get("name", "Unknown Plant")
                for plant in self.plants
            }

            if user_input is None and len(plant_dict) > 1:
                data_schema = probatio.Schema(
                    {probatio.Required(CONF_PLANT_ID): probatio.In(plant_dict)}
                )
                return self.async_show_form(step_id="plant", data_schema=data_schema)

            if user_input is None:
                # Single plant => mark it as selected
                user_input = {CONF_PLANT_ID: list(plant_dict.keys())[0]}

            user_input[CONF_NAME] = plant_dict[user_input[CONF_PLANT_ID]]

        else:
            # Traditional API
            assert self.user_id is not None
            try:
                plant_info = await self.hass.async_add_executor_job(
                    self.api.plant_list, self.user_id
                )
            except requests.exceptions.RequestException as ex:
                _LOGGER.error("Network error during Growatt API plant list: %s", ex)
                return self.async_abort(reason=ERROR_CANNOT_CONNECT)
            except growattServer.GrowattRateLimitError as ex:
                _LOGGER.error("Rate limited during Growatt API plant list: %s", ex)
                return self.async_abort(reason=ERROR_CANNOT_CONNECT)

            # Access plant_info["data"] - validate response structure
            if not isinstance(plant_info, dict) or "data" not in plant_info:
                _LOGGER.error(
                    "Invalid response format during plant list: missing 'data' key"
                )
                return self.async_abort(reason=ERROR_CANNOT_CONNECT)

            plant_data = plant_info["data"]

            if not plant_data:
                return self.async_abort(reason=ABORT_NO_PLANTS)

            plants = {plant["plantId"]: plant["plantName"] for plant in plant_data}

            if user_input is None and len(plant_data) > 1:
                data_schema = probatio.Schema(
                    {probatio.Required(CONF_PLANT_ID): probatio.In(plants)}
                )
                return self.async_show_form(step_id="plant", data_schema=data_schema)

            if user_input is None:
                # single plant => mark it as selected
                user_input = {CONF_PLANT_ID: plant_data[0]["plantId"]}

            user_input[CONF_NAME] = plants[user_input[CONF_PLANT_ID]]

        await self.async_set_unique_id(user_input[CONF_PLANT_ID])
        self._abort_if_unique_id_configured()
        self.data.update(user_input)
        return self.async_create_entry(title=self.data[CONF_NAME], data=self.data)
