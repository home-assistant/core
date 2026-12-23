"""Config flow for the TrueNAS integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

from aiotruenas import (
    TrueNASAuthenticationError,
    TrueNASCallError,
    TrueNASClient,
    TrueNASError,
    TrueNASSystem,
)
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DOMAIN, ERRNAME_PERMISSION_DENIED

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Optional(CONF_USERNAME): str,
        probatio.Required(CONF_VERIFY_SSL, default=False): bool,
    }
)


def _with_username(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return the data with the username stripped, or dropped when blank.

    A blank username lets the integration look up the owner of the API key.
    """
    result = {key: value for key, value in data.items() if key != CONF_USERNAME}
    username = str(data.get(CONF_USERNAME) or "").strip()
    if username:
        result[CONF_USERNAME] = username
    return result


async def _async_validate_input(
    data: Mapping[str, Any],
) -> tuple[dict[str, str], str | None, str | None, str | None]:
    """Connect to TrueNAS.

    Return the errors, the system id, the hostname and the username that owns the
    API key, as far as the login had to look it up.
    """
    try:
        client = TrueNASClient(
            data[CONF_HOST],
            data[CONF_API_KEY],
            verify_ssl=data[CONF_VERIFY_SSL],
            username=_with_username(data).get(CONF_USERNAME),
        )
    except ValueError:
        # The host contains a scheme or a path.
        return {CONF_HOST: "invalid_host"}, None, None, None
    try:
        await client.connect()
        system = TrueNASSystem(client)
        system_id = await system.get_system_id()
        info = await system.get_system_info()
        # The sensors need these too; a missing permission shows up here, while
        # the user can still correct it.
        await system.get_network_interfaces()
        await system.get_system_stats(info)
    except TrueNASAuthenticationError:
        error = "invalid_auth"
    except TrueNASCallError as err:
        error = (
            "permission_denied"
            if err.errname == ERRNAME_PERMISSION_DENIED
            else "cannot_connect"
        )
    except TrueNASError:
        error = "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected exception")
        error = "unknown"
    else:
        return {}, system_id, info.hostname, client.username
    finally:
        await client.close()
    return {"base": error}, None, None, None


class TrueNASConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for TrueNAS."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})
            errors, system_id, hostname, username = await _async_validate_input(
                user_input
            )
            if not errors:
                await self.async_set_unique_id(system_id)
                self._abort_if_unique_id_configured()
                data = _with_username(user_input)
                # Keep the owner the login looked up, so setup does not repeat it.
                if username and CONF_USERNAME not in data:
                    data[CONF_USERNAME] = username
                return self.async_create_entry(
                    title=hostname or user_input[CONF_HOST], data=data
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )
