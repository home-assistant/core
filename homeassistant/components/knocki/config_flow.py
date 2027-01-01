"""Config flow for Knocki integration."""

from typing import Any, override

from knocki import KnockiClient, KnockiConnectionError, KnockiInvalidAuthError
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import DOMAIN, LOGGER

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)


class KnockiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Knocki."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = KnockiClient(session=async_get_clientsession(self.hass))
            try:
                token_response = await client.login(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except KnockiConnectionError:
                errors["base"] = "cannot_connect"
            except KnockiInvalidAuthError:
                errors["base"] = "invalid_auth"
            except Exception:  # noqa: BLE001
                LOGGER.exception("Error logging into the Knocki API")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(token_response.user_id)
                self._abort_if_unique_id_configured()
                client.token = token_response.token
                try:
                    await client.link()
                except KnockiConnectionError:
                    errors["base"] = "cannot_connect"
                except KnockiInvalidAuthError:
                    errors["base"] = "invalid_auth"
                except Exception:  # noqa: BLE001
                    LOGGER.exception("Error linking with the Knocki API")
                    errors["base"] = "unknown"
                else:
                    return self.async_create_entry(
                        title=user_input[CONF_USERNAME],
                        data={
                            CONF_TOKEN: token_response.token,
                        },
                    )
        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=DATA_SCHEMA,
        )

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a DHCP discovery."""
        device_registry = dr.async_get(self.hass)
        for device in device_registry.async_get_devices(
            identifiers={(DOMAIN, discovery_info.hostname)}
        ):
            device_registry.async_update_device(
                device.id,
                new_connections={
                    (dr.CONNECTION_NETWORK_MAC, discovery_info.macaddress)
                },
            )
        return await super().async_step_dhcp(discovery_info)
