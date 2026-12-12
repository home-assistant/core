"""Config flow for the Meraki integration."""

import logging
from typing import Any, override

from meraki import APIError
import probatio

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import async_create_client, is_auth_error
from .const import CONF_NETWORKS, CONF_ORGANIZATION_ID, CONF_VLANS, DOMAIN
from .coordinator import MerakiConfigEntry

_LOGGER = logging.getLogger(__name__)

MAX_VLAN_ID = 4094

API_KEY_SCHEMA = probatio.Schema(
    {probatio.Required(probatio.Secret(CONF_API_KEY)): str}
)


class MerakiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Meraki."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: MerakiConfigEntry) -> MerakiOptionsFlow:
        """Return the options flow."""
        return MerakiOptionsFlow()

    def __init__(self) -> None:
        """Initialize the flow."""
        self._api_key = ""
        self._organizations: dict[str, str] = {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._api_key = user_input[CONF_API_KEY]
            errors = await self._async_fetch_organizations(self._api_key)
            if not errors:
                if len(self._organizations) == 1:
                    return await self._async_create_organization_entry(
                        next(iter(self._organizations))
                    )
                return await self.async_step_organization()

        return self.async_show_form(
            step_id="user", data_schema=API_KEY_SCHEMA, errors=errors
        )

    async def async_step_organization(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose one of the organizations the API key can access."""
        if user_input is not None:
            return await self._async_create_organization_entry(
                user_input[CONF_ORGANIZATION_ID]
            )

        options = [
            SelectOptionDict(value=organization_id, label=name)
            for organization_id, name in sorted(
                self._organizations.items(), key=lambda item: item[1].lower()
            )
        ]
        return self.async_show_form(
            step_id="organization",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ORGANIZATION_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def _async_create_organization_entry(
        self, organization_id: str
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(organization_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=self._organizations[organization_id],
            data={CONF_API_KEY: self._api_key, CONF_ORGANIZATION_ID: organization_id},
        )

    async def _async_fetch_organizations(self, api_key: str) -> dict[str, str]:
        """Look up the organizations of an API key; return errors, if any."""
        try:
            async with await async_create_client(self.hass, api_key) as client:
                organizations = await client.organizations.getOrganizations(
                    total_pages="all"
                )
        except APIError as err:
            return {"base": "invalid_auth" if is_auth_error(err) else "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return {"base": "unknown"}
        if not organizations:
            return {"base": "no_organizations"}
        self._organizations = {
            organization["id"]: organization["name"] for organization in organizations
        }
        return {}


class MerakiOptionsFlow(OptionsFlowWithReload):
    """Choose the networks and VLANs of the clients that get a tracker."""

    config_entry: MerakiConfigEntry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose networks and VLANs; none chosen means all of them."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                vlans = sorted({_vlan_id(vlan) for vlan in user_input[CONF_VLANS]})
            except ValueError:
                errors[CONF_VLANS] = "invalid_vlan"
            else:
                return self.async_create_entry(
                    data={
                        CONF_NETWORKS: user_input[CONF_NETWORKS],
                        CONF_VLANS: [str(vlan) for vlan in vlans],
                    }
                )

        networks = dict(self.config_entry.runtime_data.data.networks)
        # Keep chosen networks that are gone, so saving does not drop them.
        for network_id in self.config_entry.options.get(CONF_NETWORKS, []):
            networks.setdefault(network_id, network_id)
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_NETWORKS, default=[]): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=network_id, label=name)
                            for network_id, name in sorted(
                                networks.items(), key=lambda item: item[1].lower()
                            )
                        ],
                        multiple=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                # The API has no list of VLANs for every type of network.
                probatio.Optional(CONF_VLANS, default=[]): SelectSelector(
                    SelectSelectorConfig(
                        options=[],
                        multiple=True,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self.config_entry.options
            ),
            errors=errors,
        )


def _vlan_id(value: str) -> int:
    """Return a VLAN ID as a number; raise ValueError if it is not one."""
    vlan = int(value)
    if not 1 <= vlan <= MAX_VLAN_ID:
        raise ValueError(value)
    return vlan
