"""Config flow for the Concord232 integration."""

import asyncio
from collections.abc import Collection
import logging
from typing import Any, override

from concord232 import client as concord232_client
import probatio
import requests

from homeassistant.config_entries import (
    SOURCE_IMPORT,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_CODE,
    CONF_HOST,
    CONF_MODE,
    CONF_NAME,
    CONF_PORT,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util.hass_dict import HassKey

from . import (
    DATA_YAML_IMPORTS,
    PLATFORMS,
    Concord232ConfigEntry,
    build_url,
    entry_platforms,
    normalize_host,
)
from .const import (
    CONF_EXCLUDE_ZONES,
    CONF_PLATFORMS,
    CONF_ZONE_TYPES,
    CONNECT_TIMEOUT,
    DEFAULT_MODE,
    DEFAULT_PORT,
    DOMAIN,
    MODE_AUDIBLE,
    MODE_SILENT,
)

_LOGGER = logging.getLogger(__name__)

DATA_IMPORTED_ALARMS: HassKey[set[tuple[str, int]]] = HassKey(
    f"{DOMAIN}_imported_alarms"
)
# Zone options of the binary sensor YAML blocks imported since startup, per
# server: the zones every block excludes and the merged device classes
DATA_IMPORTED_ZONES: HassKey[dict[tuple[str, int], tuple[set[int], dict[str, str]]]] = (
    HassKey(f"{DOMAIN}_imported_zones")
)

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    }
)

OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_CODE): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        probatio.Required(CONF_MODE, default=DEFAULT_MODE): SelectSelector(
            SelectSelectorConfig(
                options=[MODE_AUDIBLE, MODE_SILENT],
                mode=SelectSelectorMode.DROPDOWN,
                translation_key="arm_home_mode",
            )
        ),
    }
)


# The abort reasons of an import that failed, each with its own repair issue
IMPORT_ERRORS = ("cannot_connect", "invalid_host")


def _normalize_mode(mode: str) -> str:
    """Return the arm-home mode for the mode of a YAML alarm panel.

    The YAML schema accepted any string and only an exact "silent" armed
    silently, so every other value keeps arming audibly. The options flow
    only offers the known modes.
    """
    return MODE_SILENT if mode == MODE_SILENT else MODE_AUDIBLE


def _try_connect(host: str, port: int, platforms: Collection[Platform]) -> str | None:
    """Return an error key, or None when a Concord232 server answers.

    The endpoints the setup of an entry with these platforms uses are
    checked, so an entry is only created when it can be set up.
    """
    try:
        url = build_url(host, port)
    except ValueError:
        return "invalid_host"
    try:
        client = concord232_client.Client(url)
        client.list_partitions()
        if Platform.BINARY_SENSOR in platforms:
            client.list_zones()
    # KeyError, TypeError: the host answered with JSON that is not concord232's
    except requests.exceptions.RequestException, KeyError, TypeError:
        return "cannot_connect"
    return None


async def _async_try_connect(
    hass: HomeAssistant, host: str, port: int, platforms: Collection[Platform]
) -> str | None:
    """Return an error key, or None when a Concord232 server answers in time."""
    try:
        # The client library sets no timeout on its requests
        async with asyncio.timeout(CONNECT_TIMEOUT):
            return await hass.async_add_executor_job(
                _try_connect, host, port, platforms
            )
    except TimeoutError:
        return "cannot_connect"


class Concord232ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a Concord232 config flow."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: Concord232ConfigEntry,
    ) -> Concord232OptionsFlow:
        """Create the options flow."""
        return Concord232OptionsFlow()

    @classmethod
    @callback
    @override
    def async_supports_options_flow(cls, config_entry: Concord232ConfigEntry) -> bool:
        """Return options flow support for this entry.

        The options configure the alarm control panel, which an entry
        imported from YAML without one does not have.
        """
        return Platform.ALARM_CONTROL_PANEL in entry_platforms(config_entry)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_HOST: normalize_host(user_input[CONF_HOST]),
                CONF_PORT: user_input[CONF_PORT],
            }
            self._async_abort_entries_match(data)
            # An entry created here sets up all platforms
            error = await _async_try_connect(
                self.hass, data[CONF_HOST], data[CONF_PORT], PLATFORMS
            )
            if error is None:
                return self.async_create_entry(title=data[CONF_HOST], data=data)
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a config entry from YAML platform configuration."""
        host = normalize_host(import_data[CONF_HOST])
        port: int = import_data[CONF_PORT]
        # The other YAML blocks of this server that wait to be imported are
        # imported with this one, so the entry is only written once
        blocks = [import_data]
        if pending := self.hass.data.get(DATA_YAML_IMPORTS, {}).get((host, port)):
            blocks += pending.blocks
            pending.blocks.clear()
        result = await self._async_handle_import(host, port, blocks)

        if (
            result["type"] is FlowResultType.ABORT
            and (reason := result["reason"]) in IMPORT_ERRORS
        ):
            # Scoped per server: several YAML endpoints can import independently
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"deprecated_yaml_import_issue_{reason}_{host}_{port}",
                breaks_in_ha_version="2027.6.0",
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key=f"deprecated_yaml_import_issue_{reason}",
                translation_placeholders={"host": host, "port": str(port)},
            )
            return result

        if any(CONF_NAME in block for block in blocks):
            self.hass.data.setdefault(DATA_IMPORTED_ALARMS, set()).add((host, port))
        # A malformed host never imports, so only this issue can be outdated
        ir.async_delete_issue(
            self.hass,
            DOMAIN,
            f"deprecated_yaml_import_issue_cannot_connect_{host}_{port}",
        )
        ir.async_create_issue(
            self.hass,
            HOMEASSISTANT_DOMAIN,
            f"deprecated_yaml_{DOMAIN}",
            breaks_in_ha_version="2027.6.0",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_yaml",
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": "Concord232",
            },
        )
        return result

    async def _async_handle_import(
        self, host: str, port: int, blocks: list[dict[str, Any]]
    ) -> ConfigFlowResult:
        """Create or update the config entry for imported YAML configuration."""
        platforms: set[Platform] = set()
        alarm_options: dict[str, Any] = {}
        zone_options: dict[str, Any] | None = None
        for block in blocks:
            # Only the alarm platform's YAML carries a name
            if CONF_NAME not in block:
                platforms.add(Platform.BINARY_SENSOR)
                zone_options = self._async_aggregate_zone_options(host, port, block)
            elif Platform.ALARM_CONTROL_PANEL in platforms or (
                host,
                port,
            ) in self.hass.data.get(DATA_IMPORTED_ALARMS, ()):
                self._async_report_ignored_alarm(host, port, block[CONF_NAME])
            else:
                platforms.add(Platform.ALARM_CONTROL_PANEL)
                alarm_options = {
                    key: block[key] for key in (CONF_NAME, CONF_CODE) if key in block
                }
                if CONF_MODE in block:
                    alarm_options[CONF_MODE] = _normalize_mode(block[CONF_MODE])
        if not platforms:
            return self.async_abort(reason="already_configured")

        for entry in self._async_current_entries(include_ignore=False):
            if entry.data[CONF_HOST] != host or entry.data[CONF_PORT] != port:
                continue
            # YAML never changes an entry created in the UI
            if entry.source == SOURCE_IMPORT:
                self._async_update_imported_entry(
                    entry, platforms, alarm_options, zone_options
                )
            return self.async_abort(reason="already_configured")

        if error := await _async_try_connect(self.hass, host, port, platforms):
            return self.async_abort(reason=error)

        options = dict(alarm_options)
        if zone_options is not None:
            options.update({key: value for key, value in zone_options.items() if value})
        return self.async_create_entry(
            title=alarm_options.get(CONF_NAME, host),
            data={
                CONF_HOST: host,
                CONF_PORT: port,
                # The entry only sets up the platforms the YAML configured
                CONF_PLATFORMS: sorted(platform.value for platform in platforms),
            },
            options=options,
        )

    @callback
    def _async_update_imported_entry(
        self,
        entry: Concord232ConfigEntry,
        platforms: set[Platform],
        alarm_options: dict[str, Any],
        zone_options: dict[str, Any] | None,
    ) -> None:
        """Merge imported YAML configuration into the entry it created earlier.

        Nothing is written, and the entry does not reload, when the YAML
        did not change since the last start.
        """
        current_platforms = set(entry_platforms(entry))
        if (
            Platform.ALARM_CONTROL_PANEL in platforms
            and Platform.ALARM_CONTROL_PANEL not in current_platforms
        ):
            # The YAML adds the alarm panel to an entry that only had zone
            # sensors: the new panel gets the name, code and mode of its YAML.
            # A code or mode the entry stored without a panel is dropped, so
            # it cannot gate a panel whose YAML sets no code
            options = {
                key: value
                for key, value in entry.options.items()
                if key not in (CONF_CODE, CONF_MODE)
            } | alarm_options
        else:
            # Name, code, mode and title only fill gaps: the UI can change
            # code and mode, and the name must stay what the panel started with
            options = {**alarm_options, **entry.options}
        if zone_options is not None:
            # Zone options have no UI, so the sensor YAML stays authoritative
            for key, value in zone_options.items():
                options.pop(key, None)
                if value:
                    options[key] = value
        data = dict(entry.data)
        if not platforms <= current_platforms:
            data[CONF_PLATFORMS] = sorted(
                platform.value for platform in platforms | current_platforms
            )
        title = entry.title
        if CONF_NAME in alarm_options and title == entry.data[CONF_HOST]:
            title = alarm_options[CONF_NAME]
        self.hass.config_entries.async_update_entry(
            entry, data=data, options=options, title=title
        )

    @callback
    def _async_report_ignored_alarm(self, host: str, port: int, name: str) -> None:
        """Report a YAML alarm panel for a server that already has one."""
        _LOGGER.warning(
            "Ignoring YAML alarm control panel %s: the Concord232 server "
            "at %s:%s is already configured by another YAML alarm "
            "control panel and only one panel per server is supported",
            name,
            host,
            port,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"yaml_alarm_panel_not_imported_{host}_{port}_{name}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="yaml_alarm_panel_not_imported",
            translation_placeholders={"name": name, "host": host, "port": str(port)},
        )

    @callback
    def _async_aggregate_zone_options(
        self, host: str, port: int, import_data: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the zone options of all sensor YAML blocks for a server.

        Each YAML block used to create its own sensors, so a zone stays
        excluded only when every block excludes it. The blocks imported so
        far are kept in memory only: after a restart the aggregate is built
        again from the YAML as it is then.
        """
        exclude: set[int] = set(import_data.get(CONF_EXCLUDE_ZONES, ()))
        # JSON storage requires string keys
        zone_types: dict[str, str] = {
            str(number): zone_type
            for number, zone_type in import_data.get(CONF_ZONE_TYPES, {}).items()
            if number not in exclude
        }
        imported = self.hass.data.setdefault(DATA_IMPORTED_ZONES, {})
        if (previous := imported.get((host, port))) is not None:
            exclude &= previous[0]
            # The first block to set a zone's device class keeps it
            zone_types |= previous[1]
        imported[(host, port)] = (exclude, zone_types)
        return {CONF_EXCLUDE_ZONES: sorted(exclude), CONF_ZONE_TYPES: zone_types}


class Concord232OptionsFlow(OptionsFlow):
    """Handle Concord232 options (arm code and arm-home mode)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if Platform.ALARM_CONTROL_PANEL not in entry_platforms(self.config_entry):
            return self.async_abort(reason="no_alarm_panel")
        if user_input is not None:
            options = {**user_input}
            # An explicit "" keeps a later YAML import from refilling a cleared code
            options.setdefault(CONF_CODE, "")
            # The panel name and the zone options come from YAML only; this
            # form does not expose them
            for key in (CONF_NAME, CONF_EXCLUDE_ZONES, CONF_ZONE_TYPES):
                if key in self.config_entry.options:
                    options[key] = self.config_entry.options[key]
            return self.async_create_entry(data=options)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, dict(self.config_entry.options)
            ),
        )
