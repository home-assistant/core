"""Config flow for the ADS integration."""

from collections.abc import Iterable, Mapping
from functools import partial
import logging
from typing import Any, override
from uuid import uuid4

import probatio
import pyads

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_DEVICE,
    CONF_IP_ADDRESS,
    CONF_NAME,
    CONF_PLATFORM,
    CONF_PORT,
    Platform,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_COMPONENTS,
    DEFAULT_PORT,
    DOMAIN,
    ELEMENTARY_SYMBOL_TYPES,
    SUBENTRY_TYPE_DEVICE,
)
from .forms import FORMS, SYMBOL_TYPES, VariableField
from .hub import AdsConfigEntry, check_reachable

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_DEVICE): str,
        probatio.Optional(CONF_IP_ADDRESS): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)


# ADS error code for a variable the device does not know.
ADS_ERROR_SYMBOL_NOT_FOUND = 1808


def _drop_blank_optionals(data: dict[str, Any]) -> dict[str, Any]:
    """Drop the IP address if it was left blank.

    A cleared field is submitted as an empty string, which pyads would take
    as an explicit value instead of deriving it from the AMS NetID.
    """
    return {
        key: value for key, value in data.items() if key != CONF_IP_ADDRESS or value
    }


def _is_valid_net_id(net_id: str) -> bool:
    """Return whether the AMS NetID is six numbers from 0 to 255, separated by dots."""
    parts = net_id.split(".")
    return len(parts) == 6 and all(
        # isdigit() alone accepts digits like "²" that int() rejects.
        part.isascii() and part.isdigit() and len(part) <= 3 and int(part) <= 255
        for part in parts
    )


def _host(data: Mapping[str, Any]) -> str:
    """Return the address pyads connects to, derived the same way pyads does."""
    return data.get(CONF_IP_ADDRESS) or ".".join(data[CONF_DEVICE].split(".")[:4])


def _validate_connection(data: dict[str, Any], *, reachable_only: bool) -> None:
    """Open a connection and read the device state.

    With reachable_only, only check the device accepts a TCP connection.
    """
    check_reachable(data[CONF_DEVICE], data.get(CONF_IP_ADDRESS))
    if reachable_only:
        return
    client = pyads.Connection(
        data[CONF_DEVICE], data[CONF_PORT], data.get(CONF_IP_ADDRESS)
    )
    client.open()
    try:
        # pyads returns None instead of raising when the port is closed.
        if client.read_state() is None:
            raise pyads.ADSError(err_code=1864)
    finally:
        client.close()


class AdsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ADS."""

    VERSION = 1

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentries the entry supports."""
        return {SUBENTRY_TYPE_DEVICE: AdsDeviceSubentryFlow}

    def _route_in_use(self, data: dict[str, Any]) -> bool:
        """Return whether the loaded hub holds a route to the NetID elsewhere.

        The AMS router keeps one route per NetID, so on Linux a second
        connection to it at another address is refused while the hub runs.
        The reload connects to the new address anyway.
        """
        if self.source != SOURCE_RECONFIGURE:
            return False
        entry = self._get_reconfigure_entry()
        return (
            entry.state is ConfigEntryState.LOADED
            and entry.data[CONF_DEVICE] == data[CONF_DEVICE]
            and _host(entry.data) != _host(data)
        )

    async def _async_validate(self, data: dict[str, Any]) -> str | None:
        """Validate the connection and return an error key on failure."""
        try:
            await self.hass.async_add_executor_job(
                partial(
                    _validate_connection,
                    data,
                    reachable_only=self._route_in_use(data),
                )
            )
        except pyads.ADSError, OSError, RuntimeError:
            # A device that does not answer raises OSError and the AMS router
            # refusing to open a port raises RuntimeError; setup treats both as
            # connectivity failures too.
            return "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return "unknown"
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            user_input = _drop_blank_optionals(user_input)
            if not _is_valid_net_id(user_input[CONF_DEVICE]):
                # Checked first: without an IP address the NetID also names
                # the host, and a malformed one would only fail to connect.
                errors[CONF_DEVICE] = "invalid_net_id"
            elif (error := await self._async_validate(user_input)) is None:
                if self.source == SOURCE_RECONFIGURE:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(),
                        title=user_input[CONF_DEVICE],
                        data=user_input,
                    )
                return self.async_create_entry(
                    title=user_input[CONF_DEVICE], data=user_input
                )
            else:
                errors["base"] = error

        suggested_values = user_input
        if suggested_values is None and self.source == SOURCE_RECONFIGURE:
            suggested_values = dict(self._get_reconfigure_entry().data)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, suggested_values
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the ADS connection."""
        return await self.async_step_user(user_input)

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the ADS connection from configuration.yaml.

        The connection is not tested here: a device that is offline when Home
        Assistant upgrades would otherwise leave the YAML entities without a
        connection. Setting up the entry retries until the device answers.
        """
        import_data = _drop_blank_optionals(import_data)
        if not _is_valid_net_id(import_data[CONF_DEVICE]):
            return self.async_abort(reason="invalid_net_id")
        return self.async_create_entry(title=import_data[CONF_DEVICE], data=import_data)


def _base_symbol_type(symbol_type: str) -> str:
    """Return the type without its length, such as STRING for STRING(80)."""
    return symbol_type.partition("(")[0].strip().upper()


def _join(names: Iterable[str]) -> str:
    """Return names for a sentence that sets the placeholder in code style."""
    return "`, `".join(names)


class AdsDeviceSubentryFlow(ConfigSubentryFlow):
    """Add or change a device made of entities for PLC variables.

    The subentry holds the entities as components, keyed by a component ID,
    so a device can later carry several entities, such as those of a building
    automation object.
    """

    _name: str
    _component_id: str
    _component: dict[str, Any]
    # The steps still to ask before saving unchecked variables, with their
    # placeholders.
    _confirm_steps: list[tuple[str, dict[str, str]]]
    # The variables of a wrong type in sections, named by the sections' error.
    _wrong_types: list[str]

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask what kind of entity the device has, then show its form."""
        if user_input is not None:
            return await self._async_start(Platform(user_input[CONF_PLATFORM]))
        if len(FORMS) == 1:
            return await self._async_start(next(iter(FORMS)))
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PLATFORM): SelectSelector(
                        SelectSelectorConfig(
                            options=list(FORMS),
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="platform",
                        )
                    )
                }
            ),
        )

    async def _async_start(self, platform: Platform) -> SubentryFlowResult:
        """Show the empty form of a new entity."""
        self._component_id = uuid4().hex
        return await self._async_step_platform(platform, None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change the device's entity."""
        subentry = self._get_reconfigure_subentry()
        # Every device has a single entity so far.
        self._component_id, component = next(
            iter(subentry.data[CONF_COMPONENTS].items())
        )
        return await self._async_step_platform(Platform(component[CONF_PLATFORM]), None)

    async def async_step_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for the switch's name and variables."""
        return await self._async_step_platform(Platform.SWITCH, user_input)

    async def _async_step_platform(
        self, platform: Platform, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Ask for the name and variables of an entity of the platform."""
        form = FORMS[platform]
        errors: dict[str, str] = {}
        self._wrong_types = []

        if user_input is not None:
            values = form.flatten(user_input)
            self._name = user_input[CONF_NAME]
            self._component = {CONF_PLATFORM: platform, **values}
            variables = {
                field: values[field.key]
                for field in form.fields
                if isinstance(field, VariableField) and field.key in values
            }
            try:
                errors = await self._async_check_variables(variables)
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Report a problem of every field and section at once.
                if form.check is not None:
                    errors = {
                        form.error_key(key): error
                        for key, error in form.check(values).items()
                    } | errors
                if not errors:
                    return self._async_confirm_or_finish()

        suggested_values = user_input or {}
        if user_input is None and self.source == SOURCE_RECONFIGURE:
            subentry = self._get_reconfigure_subentry()
            suggested_values = {
                CONF_NAME: subentry.title,
                **form.nest(subentry.data[CONF_COMPONENTS][self._component_id]),
            }

        return self.async_show_form(
            step_id=platform,
            data_schema=self.add_suggested_values_to_schema(
                form.build_schema(suggested_values), suggested_values
            ),
            errors=errors,
            description_placeholders={"variables": _join(self._wrong_types)},
        )

    async def _async_check_variables(
        self, variables: Mapping[VariableField, str]
    ) -> dict[str, str]:
        """Check each variable is of the kind its field needs on the PLC.

        Returns the errors of the fields whose variable is known to be of another
        type. Variables that could not be checked get a step that asks to save
        them anyway.
        """
        self._confirm_steps = []
        all_variables = _join(variables.values())
        entry: AdsConfigEntry = self._get_entry()
        if entry.state is not ConfigEntryState.LOADED:
            self._confirm_steps = [("confirm_not_loaded", {"adsvar": all_variables})]
            return {}
        errors: dict[str, str] = {}
        not_found: list[str] = []
        unknown: dict[str, str] = {}
        for field, ads_var in variables.items():
            try:
                symbol_type = await self.hass.async_add_executor_job(
                    entry.runtime_data.get_symbol_type, ads_var
                )
            except (pyads.ADSError, RuntimeError) as err:
                if (
                    isinstance(err, pyads.ADSError)
                    and err.err_code == ADS_ERROR_SYMBOL_NOT_FOUND
                ):
                    not_found.append(ads_var)
                    continue
                # The PLC does not answer, or the AMS router refuses the request.
                self._confirm_steps = [
                    (
                        "confirm_cannot_connect",
                        {"adsvar": all_variables, "error": str(err)},
                    )
                ]
                return errors
            base_type = _base_symbol_type(symbol_type)
            if base_type in SYMBOL_TYPES[field.kind]:
                continue
            if base_type in ELEMENTARY_SYMBOL_TYPES:
                if field.section is None:
                    errors[field.key] = f"not_{field.kind}"
                else:
                    errors[field.section] = "wrong_types"
                    self._wrong_types.append(ads_var)
            else:
                unknown[ads_var] = symbol_type
        if not_found:
            self._confirm_steps.append(
                ("confirm_not_found", {"adsvar": _join(not_found)})
            )
        if unknown:
            self._confirm_steps.append(
                (
                    "confirm_unknown_type",
                    {"adsvar": _join(unknown), "type": _join(unknown.values())},
                )
            )
        return errors

    @callback
    def _async_confirm_or_finish(self) -> SubentryFlowResult:
        """Ask about the next unchecked variables, or save the device."""
        if not self._confirm_steps:
            return self._async_finish()
        step_id, placeholders = self._confirm_steps[0]
        return self.async_show_form(
            step_id=step_id, description_placeholders=placeholders
        )

    @callback
    def _async_step_confirm(
        self, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Go on once the user accepts the unchecked variables."""
        if user_input is not None:
            self._confirm_steps.pop(0)
        return self._async_confirm_or_finish()

    async def async_step_confirm_not_loaded(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask to save the entity while the connection is not set up."""
        return self._async_step_confirm(user_input)

    async def async_step_confirm_not_found(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask to save an entity for a variable the PLC does not know."""
        return self._async_step_confirm(user_input)

    async def async_step_confirm_cannot_connect(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask to save the entity while the PLC does not answer."""
        return self._async_step_confirm(user_input)

    async def async_step_confirm_unknown_type(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask to save an entity for a variable of an unconfirmed type."""
        return self._async_step_confirm(user_input)

    @callback
    def _async_finish(self) -> SubentryFlowResult:
        """Create or update the subentry."""
        data = {CONF_COMPONENTS: {self._component_id: self._component}}
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._name,
                data=data,
            )
        return self.async_create_entry(title=self._name, data=data)
