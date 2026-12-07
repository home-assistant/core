"""Config flow for the OpenWrt (ubus) integration."""

from typing import Any, override

from openwrt.ubus import Ubus
import probatio

from homeassistant.components.device_tracker.const import CONF_CONSIDER_HOME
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
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_DHCP_SOFTWARE,
    CONFIG_ENTRY_VERSION,
    DEFAULT_DHCP_SOFTWARE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DHCP_SOFTWARES,
    DOMAIN,
    SUBENTRY_TYPE_ROUTER,
)
from .coordinator import UbusConfigEntry
from .hub import _host_held_by_other_entry, hub_manager

STEP_USER_DATA_SCHEMA = probatio.Schema(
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
        probatio.Optional(CONF_CONSIDER_HOME): NumberSelector(
            NumberSelectorConfig(
                # Leave time for the next poll to complete.
                min=60,
                max=86400,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
    }
)


def validate_connection(data: dict[str, Any]) -> None:
    """Validate that we can log in to the router with the given configuration."""
    scheme = "https" if data.get(CONF_SSL, DEFAULT_SSL) else "http"
    ubus = Ubus(
        f"{scheme}://{data[CONF_HOST]}/ubus",
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        verify=data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
    )
    try:
        session_id = ubus.connect()
    except PermissionError as err:
        raise InvalidAuth from err
    except (ConnectionError, TypeError) as err:
        # openwrt-ubus-rpc raises TypeError when the HTTP request itself fails.
        raise CannotConnect from err
    if session_id is None:
        raise InvalidAuth


class UbusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for OpenWrt (ubus)."""

    # The hub entry holds no data of its own; an older release which reads
    # the router data from entry.data must reject such an entry instead of
    # adopting it, which a version-2 entry guarantees.
    VERSION = CONFIG_ENTRY_VERSION

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: UbusConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentry types this integration supports.

        The capability is advertised unconditionally, as core caches it
        without an invalidation hook: hiding the flow while the entry
        still carries its router in entry.data would keep it hidden after
        setup converts that router into a subentry. The router flow
        itself refuses a host which the entry's own data still carries.
        An entry on a newer schema is refused, as this release cannot
        read its subentries.
        """
        if config_entry.version > CONFIG_ENTRY_VERSION:
            return {}
        return {SUBENTRY_TYPE_ROUTER: RouterSubentryFlow}

    @staticmethod
    @override
    @callback
    def async_get_options_flow(config_entry: UbusConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return UbusOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step.

        The entry is a pure hub, so a second entry flow is rejected; routers
        are added as subentries of the existing entry.
        """
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self.hass.async_add_executor_job(validate_connection, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            else:
                # A concurrent flow may have created the hub while the
                # validation was in flight.
                if self._async_current_entries():
                    return self.async_abort(reason="already_configured")
                return self.async_create_entry(
                    **hub_manager(self.hass).async_new_hub(user_input)
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a configuration from configuration.yaml."""
        manager = hub_manager(self.hass)
        if manager.async_host_is_known(import_data[CONF_HOST]):
            return self.async_abort(reason="already_configured")

        try:
            await self.hass.async_add_executor_job(validate_connection, import_data)
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        except InvalidAuth:
            return self.async_abort(reason="invalid_auth")

        # A concurrent import may have created the hub while the
        # validation was in flight.
        if (hub := manager.hub) is None:
            return self.async_create_entry(**manager.async_new_hub(import_data))

        # A concurrent import may have added this host itself.
        try:
            manager.async_add_router(hub, import_data)
        except AbortFlow:
            return self.async_abort(reason="already_configured")
        return self.async_abort(reason="added_to_hub")


class RouterSubentryFlow(ConfigSubentryFlow):
    """Handle the subentry flow for adding and modifying a router."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle the step to add a router."""
        entry = self._get_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            if any(
                subentry.unique_id == user_input[CONF_HOST]
                for subentry in entry.subentries.values()
            ) or (
                # An entry which still carries its router in data will
                # convert it into a subentry on setup, so adding the same
                # host now would collide with the converted one.
                entry.data.get(CONF_HOST) == user_input[CONF_HOST]
            ):
                errors["base"] = "already_configured"
            else:
                try:
                    await self.hass.async_add_executor_job(
                        validate_connection, user_input
                    )
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except InvalidAuth:
                    errors["base"] = "invalid_auth"
                else:
                    return self.async_create_entry(
                        title=user_input[CONF_HOST],
                        data=user_input,
                        unique_id=user_input[CONF_HOST],
                    )
        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle the step to change a router.

        Finishes with an update-and-abort: the entry's update listener
        polls the new router right away, and the combined update-and-reload
        helper is unusable for an entry with update listeners.
        """
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            if any(
                other.unique_id == user_input[CONF_HOST]
                for other in entry.subentries.values()
                if other is not subentry
            ) or (
                # An entry which still carries its router in data will
                # convert it into a subentry on setup, so changing to
                # that host now would collide with the converted one.
                entry.data.get(CONF_HOST) == user_input[CONF_HOST]
            ):
                errors["base"] = "already_configured"
            else:
                try:
                    await self.hass.async_add_executor_job(
                        validate_connection, user_input
                    )
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except InvalidAuth:
                    errors["base"] = "invalid_auth"
                else:
                    # A successful reconfigure is the "Change router"
                    # the collision repair on this subentry points at;
                    # it clears only when no entry other than this one
                    # still holds the host, as while a colliding
                    # duplicate lives the repair's conflict lives too.
                    if not _host_held_by_other_entry(
                        self.hass, entry, user_input[CONF_HOST]
                    ):
                        ir.async_delete_issue(
                            self.hass,
                            DOMAIN,
                            f"migration_host_collision_{subentry.subentry_id}",
                        )
                    return self.async_update_and_abort(
                        entry,
                        subentry,
                        data=user_input,
                        unique_id=user_input[CONF_HOST],
                        title=user_input[CONF_HOST],
                    )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, dict(subentry.data)
            ),
            errors=errors,
        )


class UbusOptionsFlow(OptionsFlow):
    """Handle the options flow for the OpenWrt (ubus) entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options step."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )


class CannotConnect(Exception):
    """Error to indicate we cannot connect to the router."""


class InvalidAuth(Exception):
    """Error to indicate the credentials are invalid."""
