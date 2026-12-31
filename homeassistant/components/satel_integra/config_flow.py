"""Config flow for Satel Integra."""
# pylint: disable=home-assistant-config-flow-name-field  # Name field is no longer allowed in config flow schemas

import asyncio
from collections.abc import Mapping
import logging
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast, override

import probatio
from satel_integra import (
    AsyncSatel,
    SatelDeviceType,
    SatelOutputInfo,
    SatelPartitionInfo,
    SatelZoneInfo,
)
from satel_integra.exceptions import (
    SatelConnectFailedError,
    SatelConnectionInitializationError,
    SatelIntegraError,
    SatelPanelBusyError,
)

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryData,
    ConfigSubentryFlow,
    FlowType,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_CODE, CONF_HOST, CONF_NAME, CONF_PORT, Platform
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, selector

from .const import (
    CONF_ARM_HOME_MODE,
    CONF_ENABLE_TEMPERATURE_SENSOR,
    CONF_ENCRYPTION_KEY,
    CONF_OUTPUT_NUMBER,
    CONF_PARTITION_NUMBER,
    CONF_SWITCHABLE_OUTPUT_NUMBER,
    CONF_ZONE_NUMBER,
    CONF_ZONE_TYPE,
    DEFAULT_CONF_ARM_HOME_MODE,
    DEFAULT_PORT,
    DOMAIN,
    SUBENTRY_TYPE_OUTPUT,
    SUBENTRY_TYPE_PARTITION,
    SUBENTRY_TYPE_SWITCHABLE_OUTPUT,
    SUBENTRY_TYPE_ZONE,
)
from .coordinator import SatelConfigEntry

_LOGGER = logging.getLogger(__package__)

type ScanResult = tuple[
    list[SatelPartitionInfo], list[SatelZoneInfo], list[SatelOutputInfo]
]

# Only these output types are switchable, as documented by the spec
_SWITCHABLE_OUTPUT_TYPES = frozenset({24, 25, 105, 106})

CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
        probatio.Optional(probatio.Secret(CONF_ENCRYPTION_KEY)): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        ),
    }
)

OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_CODE): probatio.All(
            selector.TextSelector(
                selector.TextSelectorConfig(
                    type=selector.TextSelectorType.PASSWORD,
                    autocomplete="current-password",
                ),
            ),
            probatio.Match(r"^[0-9]+\Z", msg="invalid_code_format"),
            probatio.Length(min=4, max=16, msg="invalid_code_length"),
        ),
    }
)

ARM_HOME_MODE_OPTIONS = ["1", "2", "3"]

PARTITION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): cv.string,
        probatio.Required(
            CONF_ARM_HOME_MODE, default=DEFAULT_CONF_ARM_HOME_MODE
        ): probatio.All(
            probatio.Coerce(str),
            selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=ARM_HOME_MODE_OPTIONS,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key="arm_home_mode",
                )
            ),
            probatio.Coerce(int),
        ),
    }
)

ZONE_AND_OUTPUT_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NAME): cv.string,
        probatio.Optional(CONF_ZONE_TYPE): selector.DeviceClassSelector(
            selector.DeviceClassSelectorConfig(domain=Platform.BINARY_SENSOR),
        ),
    }
)

ZONE_SCHEMA = ZONE_AND_OUTPUT_SCHEMA.extend(
    {
        probatio.Required(CONF_ENABLE_TEMPERATURE_SENSOR, default=False): (
            selector.BooleanSelector()
        ),
    }
)


SWITCHABLE_OUTPUT_SCHEMA = probatio.Schema({probatio.Required(CONF_NAME): cv.string})


def _scan_result_to_subentries(result: ScanResult) -> list[ConfigSubentryData]:
    """Convert eligible discovery results into subentry configuration."""
    partitions, zones, outputs = result
    subentries: list[ConfigSubentryData] = []
    for partition in partitions:
        number = partition.device_number
        label = f"Partition {number}"
        subentries.append(
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_PARTITION,
                unique_id=f"{SUBENTRY_TYPE_PARTITION}_{number}",
                title=f"{label}: {partition.name}" if partition.name else label,
                data={
                    CONF_PARTITION_NUMBER: number,
                    CONF_NAME: partition.name or label,
                    CONF_ARM_HOME_MODE: int(DEFAULT_CONF_ARM_HOME_MODE),
                },
            )
        )
    for zone in zones:
        if zone.partition_assignment is None:
            continue
        number = zone.device_number
        label = f"Zone {number}"
        subentries.append(
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_ZONE,
                unique_id=f"{SUBENTRY_TYPE_ZONE}_{number}",
                title=f"{label}: {zone.name}" if zone.name else label,
                data={
                    CONF_ZONE_NUMBER: number,
                    CONF_NAME: zone.name or label,
                    CONF_ENABLE_TEMPERATURE_SENSOR: False,
                },
            )
        )
    for output in outputs:
        number = output.device_number
        label = f"Output {number}"
        title = f"{label}: {output.name}" if output.name else label
        name = output.name or label
        if output.type_code in _SWITCHABLE_OUTPUT_TYPES:
            subentries.append(
                ConfigSubentryData(
                    subentry_type=SUBENTRY_TYPE_SWITCHABLE_OUTPUT,
                    unique_id=f"{SUBENTRY_TYPE_SWITCHABLE_OUTPUT}_{number}",
                    title=title,
                    data={CONF_SWITCHABLE_OUTPUT_NUMBER: number, CONF_NAME: name},
                )
            )
            continue

        subentries.append(
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_OUTPUT,
                unique_id=f"{SUBENTRY_TYPE_OUTPUT}_{number}",
                title=title,
                data={CONF_OUTPUT_NUMBER: number, CONF_NAME: name},
            )
        )
    return subentries


def _subentry_resource_key(
    subentry_type: str, data: Mapping[str, Any]
) -> tuple[SatelDeviceType, int]:
    """Identify a panel resource independently of its configured output role."""
    device_type, number_key = {
        SUBENTRY_TYPE_PARTITION: (SatelDeviceType.PARTITION, CONF_PARTITION_NUMBER),
        SUBENTRY_TYPE_ZONE: (SatelDeviceType.ZONE, CONF_ZONE_NUMBER),
        SUBENTRY_TYPE_OUTPUT: (SatelDeviceType.OUTPUT, CONF_OUTPUT_NUMBER),
        SUBENTRY_TYPE_SWITCHABLE_OUTPUT: (
            SatelDeviceType.OUTPUT,
            CONF_SWITCHABLE_OUTPUT_NUMBER,
        ),
    }[subentry_type]
    return device_type, data[number_key]


async def _async_validate_zone_temperature_sensor(
    entry: SatelConfigEntry, zone_number: int
) -> dict[str, str]:
    """Validate that temperature reading can be fetched for the zone."""
    errors: dict[str, str] = {}

    try:
        temperature = await entry.runtime_data.client.controller.read_temperature(
            zone_number
        )

        if temperature is None:
            errors[CONF_ENABLE_TEMPERATURE_SENSOR] = "zone_does_not_report_temperature"

    except Exception:
        _LOGGER.exception(
            "Unexpected error while validating temperature sensor support for zone %s",
            zone_number,
        )
        errors["base"] = "unknown"

    return errors


class SatelConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a Satel Integra config flow."""

    VERSION = 2
    MINOR_VERSION = 3

    _connection_data: dict[str, Any]
    _scan_task: asyncio.Task[ScanResult | None] | None = None
    _scan_action = "connecting"
    _scan_controller: AsyncSatel | None = None

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: SatelConfigEntry,
    ) -> SatelOptionsFlow:
        """Create the options flow."""
        return SatelOptionsFlow()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: SatelConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {
            SUBENTRY_TYPE_PARTITION: PartitionSubentryFlowHandler,
            SUBENTRY_TYPE_ZONE: ZoneSubentryFlowHandler,
            SUBENTRY_TYPE_OUTPUT: OutputSubentryFlowHandler,
            SUBENTRY_TYPE_SWITCHABLE_OUTPUT: SwitchableOutputSubentryFlowHandler,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})

            errors = await self.test_connection(
                user_input[CONF_HOST],
                user_input[CONF_PORT],
                user_input.get(CONF_ENCRYPTION_KEY),
            )

            if not errors:
                self._connection_data = {
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_PORT: user_input[CONF_PORT],
                    CONF_ENCRYPTION_KEY: user_input.get(CONF_ENCRYPTION_KEY),
                }
                self._scan_task = self.hass.async_create_task(
                    self._async_scan(), eager_start=False
                )
                return await self.async_step_resource_discovery()

        return self.async_show_form(
            step_id="user",
            data_schema=CONNECTION_SCHEMA,
            errors=errors,
        )

    async def async_step_resource_discovery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Scan the panel with progress reporting."""
        if TYPE_CHECKING:
            assert self._scan_task is not None

        if self._scan_task.done():
            return self.async_show_progress_done(
                next_step_id=(
                    "finish_reconfigure_discovery"
                    if self.source == SOURCE_RECONFIGURE
                    else "finish_initial_discovery"
                )
            )

        return self.async_show_progress(
            step_id="resource_discovery",
            progress_action=self._scan_action,
            progress_task=self._scan_task,
        )

    async def _async_scan(self) -> ScanResult | None:
        """Discover partitions, zones, and outputs using one temporary connection."""
        controller = AsyncSatel(
            self._connection_data[CONF_HOST],
            self._connection_data[CONF_PORT],
            integration_key=self._connection_data[CONF_ENCRYPTION_KEY],
        )
        try:
            await controller.connect(raise_exceptions=True)
            await controller.start(enable_monitoring=False)
            return await self._async_scan_resources(controller)
        except SatelIntegraError as err:
            _LOGGER.debug("Discovery scan failed: %s", err)
            return None
        finally:
            await controller.close()

    async def _async_scan_resources(self, controller: AsyncSatel) -> ScanResult | None:
        """Scan resources without taking ownership of the controller."""
        try:
            self._scan_action = "scanning_partitions"
            self.async_notify_flow_changed()
            partitions = await controller.scan_partitions(
                on_progress=lambda completed, total: self.async_update_progress(
                    completed / total
                )
            )
            self._scan_action = "scanning_zones"
            self.async_notify_flow_changed()
            zones = await controller.scan_zones(
                on_progress=lambda completed, total: self.async_update_progress(
                    completed / total
                )
            )
            self._scan_action = "scanning_outputs"
            self.async_notify_flow_changed()
            outputs = await controller.scan_outputs(
                on_progress=lambda completed, total: self.async_update_progress(
                    completed / total
                )
            )
        except SatelIntegraError as err:
            _LOGGER.debug("Discovery scan failed: %s", err)
            return None
        return partitions, zones, outputs

    async def async_step_finish_initial_discovery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add discovered resources, or allow setup without discovery results."""
        if user_input is not None:
            return self._async_create_panel_entry()

        if TYPE_CHECKING:
            assert self._scan_task is not None

        result = self._scan_task.result()
        subentries = _scan_result_to_subentries(result) if result is not None else []
        if not subentries:
            return self.async_show_form(
                step_id="finish_initial_discovery",
                errors={
                    "base": "discovery_failed" if result is None else "nothing_found"
                },
            )
        return self._async_create_panel_entry(subentries)

    @callback
    def _async_create_panel_entry(
        self, subentries: list[ConfigSubentryData] | None = None
    ) -> ConfigFlowResult:
        """Create the panel and any discovered subentries."""
        host = self._connection_data[CONF_HOST]
        self._async_abort_entries_match({CONF_HOST: host})
        return self.async_create_entry(
            title=host, data=self._connection_data, subentries=subentries
        )

    @override
    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """Start the options flow after creating the config entry."""
        options_flow = await self.hass.config_entries.options.async_init(
            result["result"].entry_id
        )
        result["next_flow"] = (
            FlowType.OPTIONS_FLOW,
            options_flow["flow_id"],
        )
        return result

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to reconfigure."""
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["connection", "rediscover_resources"],
        )

    async def async_step_rediscover_resources(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Start discovery using the existing panel connection."""
        entry = self._get_reconfigure_entry()
        if (
            entry.state is not ConfigEntryState.LOADED
            or not entry.runtime_data.client.controller.connected
        ):
            return self.async_abort(reason="discovery_unavailable")

        self._scan_controller = entry.runtime_data.client.controller
        self._scan_task = self.hass.async_create_task(
            self._async_scan_resources(self._scan_controller),
            eager_start=False,
        )

        return await self.async_step_resource_discovery()

    async def async_step_finish_reconfigure_discovery(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add missing resources after a complete discovery scan."""
        entry = self._get_reconfigure_entry()
        if (
            entry.state is not ConfigEntryState.LOADED
            or entry.runtime_data.client.controller is not self._scan_controller
        ):
            return self.async_abort(reason="discovery_unavailable")
        if TYPE_CHECKING:
            assert self._scan_task is not None

        try:
            result = self._scan_task.result()
        except Exception:
            _LOGGER.exception("Unexpected error during discovery scan")
            return self.async_abort(reason="discovery_failed")
        if result is None:
            return self.async_abort(reason="discovery_failed")
        subentries = _scan_result_to_subentries(result)
        if not subentries:
            return self.async_abort(reason="nothing_found")
        existing_resources = {
            _subentry_resource_key(subentry.subentry_type, subentry.data)
            for subentry in entry.subentries.values()
        }
        added = False
        for subentry in subentries:
            resource_key = _subentry_resource_key(
                subentry["subentry_type"], subentry["data"]
            )
            if resource_key in existing_resources:
                continue
            self.hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    subentry_type=subentry["subentry_type"],
                    unique_id=subentry["unique_id"],
                    title=subentry["title"],
                    data=MappingProxyType(subentry["data"]),
                ),
            )
            existing_resources.add(resource_key)
            added = True
        return self.async_abort(
            reason="discovery_complete" if added else "already_discovered"
        )

    async def async_step_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure connection settings."""
        errors: dict[str, str] = {}
        reconfigure_entry = self._get_reconfigure_entry()

        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})

            # Normalize user_input to include None for missing optional encryption key
            normalized_input = {CONF_ENCRYPTION_KEY: None, **user_input}
            host = cast(str, normalized_input[CONF_HOST])
            port = cast(int, normalized_input[CONF_PORT])

            if (
                reconfigure_entry.state is not ConfigEntryState.LOADED
                or reconfigure_entry.data != normalized_input
            ):
                errors = await self.test_connection(
                    host,
                    port,
                    normalized_input.get(CONF_ENCRYPTION_KEY),
                )

            if not errors:
                update_and_abort = (
                    self.async_update_and_abort
                    if reconfigure_entry.update_listeners
                    else self.async_update_reload_and_abort
                )
                return update_and_abort(
                    reconfigure_entry,
                    data_updates={
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_ENCRYPTION_KEY: normalized_input.get(CONF_ENCRYPTION_KEY),
                    },
                    title=host,
                )

        suggested_values: dict[str, Any] = {
            **reconfigure_entry.data,
            **(user_input or {}),
        }

        return self.async_show_form(
            step_id="connection",
            data_schema=self.add_suggested_values_to_schema(
                CONNECTION_SCHEMA, suggested_values
            ),
            errors=errors,
        )

    async def test_connection(
        self, host: str, port: int, integration_key: str | None = None
    ) -> dict[str, str]:
        """Test a connection to the Satel alarm."""
        errors: dict[str, str] = {}
        controller = AsyncSatel(host, port, integration_key=integration_key)

        try:
            await controller.connect(raise_exceptions=True)
        except SatelPanelBusyError:
            errors["base"] = "panel_busy"
        except SatelConnectionInitializationError:
            errors["base"] = "connection_initialization_failed"
        except SatelConnectFailedError:
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception(
                "Unexpected error during connection test to %s:%s",
                host,
                port,
            )
            errors["base"] = "unknown"
        finally:
            await controller.close()

        return errors


class SatelOptionsFlow(OptionsFlow):
    """Handle Satel options flow."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options flow."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )


class PartitionSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for adding and modifying a partition."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to add new partition."""
        errors: dict[str, str] = {}

        if user_input is not None:
            unique_id = f"{SUBENTRY_TYPE_PARTITION}_{user_input[CONF_PARTITION_NUMBER]}"

            for existing_subentry in self._get_entry().subentries.values():
                if existing_subentry.unique_id == unique_id:
                    errors[CONF_PARTITION_NUMBER] = "already_configured"

            if not errors:
                return self.async_create_entry(
                    title=(
                        f"{user_input[CONF_NAME]} ({user_input[CONF_PARTITION_NUMBER]})"
                    ),
                    data=user_input,
                    unique_id=unique_id,
                )

        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_PARTITION_NUMBER): probatio.All(
                        probatio.Coerce(int), probatio.Range(min=1)
                    ),
                }
            ).extend(PARTITION_SCHEMA.schema),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure existing partition."""
        subconfig_entry = self._get_reconfigure_subentry()

        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subconfig_entry,
                title=(
                    f"{user_input[CONF_NAME]}"
                    f" ({subconfig_entry.data[CONF_PARTITION_NUMBER]})"
                ),
                data_updates=user_input,
            )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                PARTITION_SCHEMA,
                subconfig_entry.data,
            ),
            description_placeholders={
                "partition_number": subconfig_entry.data[CONF_PARTITION_NUMBER]
            },
        )


class ZoneSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for adding and modifying a zone."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to add new zone."""
        errors: dict[str, str] = {}

        if user_input is not None:
            unique_id = f"{SUBENTRY_TYPE_ZONE}_{user_input[CONF_ZONE_NUMBER]}"

            for existing_subentry in self._get_entry().subentries.values():
                if existing_subentry.unique_id == unique_id:
                    errors[CONF_ZONE_NUMBER] = "already_configured"

            if not errors and user_input.get(CONF_ENABLE_TEMPERATURE_SENSOR, False):
                if self._get_entry().state is not ConfigEntryState.LOADED:
                    return self.async_abort(reason="entry_not_loaded")

                errors = await _async_validate_zone_temperature_sensor(
                    self._get_entry(),
                    user_input[CONF_ZONE_NUMBER],
                )

            if not errors:
                return self.async_create_entry(
                    title=f"{user_input[CONF_NAME]} ({user_input[CONF_ZONE_NUMBER]})",
                    data=user_input,
                    unique_id=unique_id,
                )

        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_ZONE_NUMBER): probatio.All(
                            probatio.Coerce(int), probatio.Range(min=1)
                        ),
                    }
                ).extend(ZONE_SCHEMA.schema),
                user_input or {},
            ),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure existing zone."""
        subconfig_entry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}

        if user_input is not None:
            if user_input.get(
                CONF_ENABLE_TEMPERATURE_SENSOR, False
            ) and not subconfig_entry.data.get(CONF_ENABLE_TEMPERATURE_SENSOR, False):
                if self._get_entry().state is not ConfigEntryState.LOADED:
                    return self.async_abort(reason="entry_not_loaded")

                errors = await _async_validate_zone_temperature_sensor(
                    self._get_entry(),
                    subconfig_entry.data[CONF_ZONE_NUMBER],
                )

            if not errors:
                return self.async_update_and_abort(
                    self._get_entry(),
                    subconfig_entry,
                    title=(
                        f"{user_input[CONF_NAME]}"
                        f" ({subconfig_entry.data[CONF_ZONE_NUMBER]})"
                    ),
                    data_updates={CONF_ZONE_TYPE: None, **user_input},
                )

        suggested_values: dict[str, Any] = {
            **subconfig_entry.data,
            **(user_input or {}),
        }

        return self.async_show_form(
            step_id="reconfigure",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                ZONE_SCHEMA, suggested_values
            ),
            description_placeholders={
                "zone_number": subconfig_entry.data[CONF_ZONE_NUMBER]
            },
        )


class OutputSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for adding and modifying a output."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to add new output."""
        errors: dict[str, str] = {}

        if user_input is not None:
            unique_id = f"{SUBENTRY_TYPE_OUTPUT}_{user_input[CONF_OUTPUT_NUMBER]}"

            for existing_subentry in self._get_entry().subentries.values():
                if existing_subentry.unique_id == unique_id:
                    errors[CONF_OUTPUT_NUMBER] = "already_configured"

            if not errors:
                return self.async_create_entry(
                    title=f"{user_input[CONF_NAME]} ({user_input[CONF_OUTPUT_NUMBER]})",
                    data=user_input,
                    unique_id=unique_id,
                )

        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_OUTPUT_NUMBER): probatio.All(
                        probatio.Coerce(int), probatio.Range(min=1)
                    ),
                }
            ).extend(ZONE_AND_OUTPUT_SCHEMA.schema),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure existing output."""
        subconfig_entry = self._get_reconfigure_subentry()

        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subconfig_entry,
                title=(
                    f"{user_input[CONF_NAME]}"
                    f" ({subconfig_entry.data[CONF_OUTPUT_NUMBER]})"
                ),
                data_updates={CONF_ZONE_TYPE: None, **user_input},
            )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                ZONE_AND_OUTPUT_SCHEMA, subconfig_entry.data
            ),
            description_placeholders={
                "output_number": subconfig_entry.data[CONF_OUTPUT_NUMBER]
            },
        )


class SwitchableOutputSubentryFlowHandler(ConfigSubentryFlow):
    """Handle subentry flow for adding and modifying a switchable output."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """User flow to add new switchable output."""
        errors: dict[str, str] = {}

        if user_input is not None:
            unique_id = (
                f"{SUBENTRY_TYPE_SWITCHABLE_OUTPUT}"
                f"_{user_input[CONF_SWITCHABLE_OUTPUT_NUMBER]}"
            )

            for existing_subentry in self._get_entry().subentries.values():
                if existing_subentry.unique_id == unique_id:
                    errors[CONF_SWITCHABLE_OUTPUT_NUMBER] = "already_configured"

            if not errors:
                return self.async_create_entry(
                    title=(
                        f"{user_input[CONF_NAME]}"
                        f" ({user_input[CONF_SWITCHABLE_OUTPUT_NUMBER]})"
                    ),
                    data=user_input,
                    unique_id=unique_id,
                )

        return self.async_show_form(
            step_id="user",
            errors=errors,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_SWITCHABLE_OUTPUT_NUMBER): probatio.All(
                        probatio.Coerce(int), probatio.Range(min=1)
                    ),
                }
            ).extend(SWITCHABLE_OUTPUT_SCHEMA.schema),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Reconfigure existing switchable output."""
        subconfig_entry = self._get_reconfigure_subentry()

        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subconfig_entry,
                title=(
                    f"{user_input[CONF_NAME]}"
                    f" ({subconfig_entry.data[CONF_SWITCHABLE_OUTPUT_NUMBER]})"
                ),
                data_updates=user_input,
            )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                SWITCHABLE_OUTPUT_SCHEMA, subconfig_entry.data
            ),
            description_placeholders={
                "switchable_output_number": subconfig_entry.data[
                    CONF_SWITCHABLE_OUTPUT_NUMBER
                ]
            },
        )
