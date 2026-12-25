"""Config flow for the OpenWrt (ubus) integration."""

from typing import Any, override

from aioubus import UbusAuthenticationError, UbusError
import probatio

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import async_entry_for_router_address, async_entry_for_zone
from .const import (
    CEV_1,
    CONF_CONSIDER_HOME,
    CONF_DHCP_SOFTWARE,
    CONF_ZONE,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_DHCP_SOFTWARE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DEFAULT_ZONE,
    DHCP_SOFTWARES,
    DOMAIN,
    ISSUE_ZONE_CONTESTED,
    MIN_CONSIDER_HOME,
    SCHEMA_VERSION,
    SUBENTRY_TYPE_ROUTER,
)
from .coordinator import UbusConfigEntry, async_create_client, normalize_router_address

ROUTER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
        probatio.Optional(CONF_SSL, default=DEFAULT_SSL): bool,
        probatio.Optional(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
        probatio.Required(
            CONF_DHCP_SOFTWARE, default=DEFAULT_DHCP_SOFTWARE
        ): SelectSelector(
            SelectSelectorConfig(
                options=DHCP_SOFTWARES,
                translation_key="dhcp_software",
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
    }
)

OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            CONF_CONSIDER_HOME, default=DEFAULT_CONSIDER_HOME
        ): NumberSelector(
            NumberSelectorConfig(
                min=MIN_CONSIDER_HOME,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
    }
)


class UbusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenWrt (ubus)."""

    VERSION = SCHEMA_VERSION

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: UbusConfigEntry) -> OptionsFlow:
        """Create the options flow."""
        return UbusOptionsFlow()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: UbusConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the router subentry type this handler supports."""
        return {SUBENTRY_TYPE_ROUTER: UbusRouterSubentryFlow}

    def _async_zone_schema(self, default: str) -> probatio.Schema:
        """Return the zone picker schema, prefilled with `default`."""
        return probatio.Schema(
            {
                probatio.Required(CONF_ZONE, default=default): SelectSelector(
                    SelectSelectorConfig(
                        options=sorted(self.hass.states.async_entity_ids("zone")),
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step: pick the zone this entry tracks."""
        if user_input is not None:
            zone_id: str = user_input[CONF_ZONE]
            if async_entry_for_zone(self.hass, zone_id) is not None:
                return self.async_abort(reason="zone_already_bound")
            state = self.hass.states.get(zone_id)
            title = (state.name if state is not None else None) or zone_id
            return self.async_create_entry(title=title, data={CONF_ZONE: zone_id})
        return self.async_show_form(
            step_id="user", data_schema=self._async_zone_schema(DEFAULT_ZONE)
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the reconfigure step: move the entry to another zone."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            zone_id: str = user_input[CONF_ZONE]
            # Reject a zone *any* other entry holds — loaded or not, enabled or
            # disabled (§3.1). Core sets a domain's entries up concurrently at
            # startup and an entry becomes LOADED only at the very end of its
            # own setup, so a loaded-only check would let two entries bind the
            # same zone and both pass validation side by side, violating R2.
            holder = async_entry_for_zone(
                self.hass,
                zone_id,
                exclude_entry_id=entry.entry_id,
            )
            if holder is not None:
                errors["base"] = "zone_already_bound"
            else:
                # Resolving a contested zone deletes the collision repair (§9, R8).
                ir.async_delete_issue(
                    self.hass, DOMAIN, f"{ISSUE_ZONE_CONTESTED}_{entry.entry_id}"
                )
                # The entry has an update listener, and the shared
                # update-reload-abort helper refuses built-in integrations
                # with listeners; update, schedule the reload, and abort by
                # hand.
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_ZONE: zone_id}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(reason="reconfigure_successful")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._async_zone_schema(
                entry.data.get(CONF_ZONE, DEFAULT_ZONE)
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a configuration from configuration.yaml."""
        # §11: the host-level uniqueness abort must be subentry-aware. A router
        # already configured as a CEV 2 subentry no longer appears in any entry's
        # `data` or `options`, so matching only those would miss it and re-import
        # the unchanged YAML on every startup — each re-import landing in the
        # subsequent-entry refusal and conflict repair. Resolve the host against
        # both legacy entry data and CEV 2 subentry addresses before creating an
        # imported entry.
        host: str = normalize_router_address(import_data[CONF_HOST])
        if async_entry_for_router_address(self.hass, host) is not None:
            return self.async_abort(reason="already_configured")

        try:
            await async_create_client(self.hass, import_data).login()
        except UbusAuthenticationError:
            return self.async_abort(reason="invalid_auth")
        except UbusError, ValueError:
            return self.async_abort(reason="cannot_connect")

        result = self.async_create_entry(
            title=host, data={**import_data, CONF_HOST: host}
        )
        # §11: the YAML import path is kept as-is and still creates one CEV 1
        # entry per YAML router; the CEV 1 → CEV 2 machinery migrates each one
        # at once (async_add awaits setup, and the version mismatch with this
        # handler triggers async_migrate_entry on the same startup).
        result["version"] = CEV_1
        return result


class UbusRouterSubentryFlow(ConfigSubentryFlow):
    """Handle adding and reconfiguring a router subentry."""

    async def _async_validate_connection(self, data: dict[str, Any]) -> None:
        """Validate that we can log in to the router with the given configuration."""
        await async_create_client(self.hass, data).login()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle the initial subentry step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = normalize_router_address(user_input[CONF_HOST])
            entry = self._get_entry()
            if any(
                (stored := subentry.data.get(CONF_HOST)) is not None
                and normalize_router_address(stored) == host
                for subentry in entry.subentries.values()
            ) or (
                async_entry_for_router_address(
                    self.hass, host, exclude_entry_id=entry.entry_id
                )
                is not None
            ):
                errors["base"] = "already_configured"
            else:
                try:
                    await self._async_validate_connection(user_input)
                except UbusAuthenticationError:
                    errors["base"] = "invalid_auth"
                except UbusError, ValueError:
                    errors["base"] = "cannot_connect"
                else:
                    # The login await may have let another flow claim the
                    # address: re-check before committing.
                    if any(
                        (stored := subentry.data.get(CONF_HOST)) is not None
                        and normalize_router_address(stored) == host
                        for subentry in entry.subentries.values()
                    ) or (
                        async_entry_for_router_address(
                            self.hass, host, exclude_entry_id=entry.entry_id
                        )
                        is not None
                    ):
                        errors["base"] = "already_configured"
                    else:
                        return self.async_create_entry(
                            title=host,
                            data={**user_input, CONF_HOST: host},
                            unique_id=host,
                        )
        return self.async_show_form(
            step_id="user", data_schema=ROUTER_DATA_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle the reconfigure step; the address may change."""
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host: str = normalize_router_address(user_input[CONF_HOST])
            if any(
                other.subentry_id != subentry.subentry_id
                and (stored := other.data.get(CONF_HOST)) is not None
                and normalize_router_address(stored) == host
                for other in entry.subentries.values()
            ) or (
                async_entry_for_router_address(
                    self.hass, host, exclude_entry_id=entry.entry_id
                )
                is not None
            ):
                errors["base"] = "already_configured"
            else:
                try:
                    await self._async_validate_connection(user_input)
                except UbusAuthenticationError:
                    errors["base"] = "invalid_auth"
                except UbusError, ValueError:
                    errors["base"] = "cannot_connect"
                else:
                    # The login await may have let another flow claim the
                    # address: re-check before committing.
                    if any(
                        other.subentry_id != subentry.subentry_id
                        and (stored := other.data.get(CONF_HOST)) is not None
                        and normalize_router_address(stored) == host
                        for other in entry.subentries.values()
                    ) or (
                        async_entry_for_router_address(
                            self.hass, host, exclude_entry_id=entry.entry_id
                        )
                        is not None
                    ):
                        errors["base"] = "already_configured"
                    else:
                        # The update listener routes subentry changes to an
                        # immediate follow-up round; no reload is needed.
                        return self.async_update_and_abort(
                            entry,
                            subentry,
                            unique_id=host,
                            title=host,
                            data={**user_input, CONF_HOST: host},
                        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                ROUTER_DATA_SCHEMA, subentry.data
            ),
            errors=errors,
        )


class UbusOptionsFlow(OptionsFlow):
    """Handle the zone entry's options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options step.

        The window floor is the picker's own minimum — the schema rejects a
        shorter window before this step ever sees it.
        """
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
