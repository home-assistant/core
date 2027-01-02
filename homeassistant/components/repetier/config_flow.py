"""Config flow for the Repetier-Server integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

from aiorepetier import (
    RepetierAuthenticationError,
    RepetierClient,
    RepetierConnectionError,
    RepetierError,
    ServerInfo,
)
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DEFAULT_PORT, DOMAIN

_LOGGER = logging.getLogger(__name__)

DEFAULT_SSL = False
DEFAULT_VERIFY_SSL = True

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Required(CONF_SSL, default=DEFAULT_SSL): bool,
        probatio.Required(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
    }
)

STEP_RECONFIGURE_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): TextSelector(),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
        probatio.Optional(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Required(CONF_SSL, default=DEFAULT_SSL): bool,
        probatio.Required(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
    }
)

STEP_REAUTH_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


def _normalize_import_host(raw_host: str) -> tuple[str, bool]:
    """Normalize a legacy YAML host string and infer SSL from scheme."""
    normalized = raw_host.strip().rstrip("/")
    use_ssl = DEFAULT_SSL
    if normalized.lower().startswith("https://"):
        use_ssl = True
        normalized = normalized[8:]
    elif normalized.lower().startswith("http://"):
        normalized = normalized[7:]
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    return normalized, use_ssl


async def _async_validate_connection(
    hass: HomeAssistant,
    *,
    host: str,
    port: int,
    api_key: str,
    use_ssl: bool,
    verify_ssl: bool,
) -> tuple[str, ServerInfo]:
    """Validate Repetier-Server connection details over WebSocket and HTTP."""
    client = RepetierClient(
        host,
        port=port,
        api_key=api_key,
        use_ssl=use_ssl,
        verify_ssl=verify_ssl,
        session=async_get_clientsession(hass, verify_ssl=verify_ssl),
    )
    try:
        await client.async_connect()
        server_info = client.server_info
    finally:
        await client.async_close()

    if server_info is None:
        raise RepetierConnectionError("Missing server info from Repetier-Server")

    return client.host, server_info


class RepetierConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Repetier-Server."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial user setup step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            port: int = user_input[CONF_PORT]
            api_key: str = user_input[CONF_API_KEY]
            use_ssl: bool = user_input[CONF_SSL]
            verify_ssl: bool = user_input[CONF_VERIFY_SSL]

            try:
                host, server = await _async_validate_connection(
                    self.hass,
                    host=user_input[CONF_HOST],
                    port=port,
                    api_key=api_key,
                    use_ssl=use_ssl,
                    verify_ssl=verify_ssl,
                )
            except ValueError:
                errors["base"] = "invalid_host"
            except RepetierAuthenticationError:
                errors["base"] = "invalid_auth"
            except RepetierError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception connecting to Repetier-Server")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(server.server_uuid)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=server.server_name or server.name or host,
                    data={
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_API_KEY: api_key,
                        CONF_SSL: use_ssl,
                        CONF_VERIFY_SSL: verify_ssl,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA,
                {
                    key: value
                    for key, value in (user_input or {}).items()
                    if key != CONF_API_KEY
                },
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle import from legacy YAML configuration."""
        normalized_host, use_ssl = _normalize_import_host(import_data[CONF_HOST])
        port: int = import_data[CONF_PORT]
        api_key: str = import_data[CONF_API_KEY]
        verify_ssl = DEFAULT_VERIFY_SSL

        self._async_abort_entries_match({CONF_HOST: normalized_host, CONF_PORT: port})

        try:
            host, server = await _async_validate_connection(
                self.hass,
                host=normalized_host,
                port=port,
                api_key=api_key,
                use_ssl=use_ssl,
                verify_ssl=verify_ssl,
            )
        except RepetierAuthenticationError:
            return self.async_abort(reason="invalid_auth")
        except ValueError, RepetierError:
            return self.async_abort(reason="cannot_connect")
        except Exception:
            _LOGGER.exception("Unexpected exception importing Repetier-Server YAML")
            return self.async_abort(reason="unknown")

        await self.async_set_unique_id(server.server_uuid)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=server.server_name or server.name or host,
            data={
                CONF_HOST: host,
                CONF_PORT: port,
                CONF_API_KEY: api_key,
                CONF_SSL: use_ssl,
                CONF_VERIFY_SSL: verify_ssl,
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when the API key is rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm new API key for reauthentication."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key: str = user_input[CONF_API_KEY]
            try:
                _, server = await _async_validate_connection(
                    self.hass,
                    host=reauth_entry.data[CONF_HOST],
                    port=reauth_entry.data[CONF_PORT],
                    api_key=api_key,
                    use_ssl=reauth_entry.data[CONF_SSL],
                    verify_ssl=reauth_entry.data[CONF_VERIFY_SSL],
                )
            except RepetierAuthenticationError:
                errors["base"] = "invalid_auth"
            except RepetierError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception(
                    "Unexpected exception reauthenticating Repetier-Server"
                )
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    server.server_uuid, raise_on_progress=False
                )
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_API_KEY: api_key},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            description_placeholders={"host": reauth_entry.data[CONF_HOST]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of Repetier-Server connection details."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            port: int = user_input[CONF_PORT]
            api_key: str = (
                user_input.get(CONF_API_KEY) or reconfigure_entry.data[CONF_API_KEY]
            )
            use_ssl: bool = user_input[CONF_SSL]
            verify_ssl: bool = user_input[CONF_VERIFY_SSL]

            try:
                host, server = await _async_validate_connection(
                    self.hass,
                    host=user_input[CONF_HOST],
                    port=port,
                    api_key=api_key,
                    use_ssl=use_ssl,
                    verify_ssl=verify_ssl,
                )
            except ValueError:
                errors["base"] = "invalid_host"
            except RepetierAuthenticationError:
                errors["base"] = "invalid_auth"
            except RepetierError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception reconfiguring Repetier-Server")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    server.server_uuid, raise_on_progress=False
                )
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates={
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_API_KEY: api_key,
                        CONF_SSL: use_ssl,
                        CONF_VERIFY_SSL: verify_ssl,
                    },
                )

        suggested_values = user_input or reconfigure_entry.data
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_RECONFIGURE_DATA_SCHEMA,
                {
                    key: value
                    for key, value in suggested_values.items()
                    if key != CONF_API_KEY
                },
            ),
            errors=errors,
        )
