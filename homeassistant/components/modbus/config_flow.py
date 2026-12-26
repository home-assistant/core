"""Config flow for Modbus."""

from typing import Any, override

import probatio

from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    FlowType,
    SubentryFlowContext,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_COMMAND_OFF,
    CONF_COMMAND_ON,
    CONF_COUNT,
    CONF_ENTITIES,
    CONF_HOST,
    CONF_METHOD,
    CONF_NAME,
    CONF_PORT,
    CONF_TIMEOUT,
    CONF_TYPE,
    CONF_UNIQUE_ID,
    CONF_UNIT_OF_MEASUREMENT,
    Platform,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)
from homeassistant.util.ulid import ulid_now

from . import ModbusConfigEntry, async_is_yaml_managed
from .const import (
    CALL_TYPE_COIL,
    CALL_TYPE_DISCRETE,
    CALL_TYPE_REGISTER_HOLDING,
    CALL_TYPE_REGISTER_INPUT,
    CALL_TYPE_X_COILS,
    CALL_TYPE_X_REGISTER_HOLDINGS,
    CONF_BAUDRATE,
    CONF_BYTESIZE,
    CONF_DATA_TYPE,
    CONF_DEVICE_ADDRESS,
    CONF_ENTITY_PLATFORM,
    CONF_INPUT_TYPE,
    CONF_PARITY,
    CONF_STOPBITS,
    CONF_TARGET_TEMP,
    CONF_TITLE,
    CONF_WRITE_TYPE,
    DATA_MODBUS_HUBS,
    DOMAIN,
    RTUOVERTCP,
    SERIAL,
    SUBENTRY_TYPE_DEVICE,
    TCP,
    UDP,
    DataType,
)
from .modbus import ModbusHub
from .schemas import CONFIG_SCHEMA, PLATFORM_SCHEMAS

NETWORK_CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Optional(CONF_PORT, default=502): probatio.Port(),
        probatio.Optional(CONF_TIMEOUT, default=3): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        ),
    }
)

SERIAL_CONNECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_PORT): str,
        probatio.Optional(CONF_BAUDRATE, default=9600): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        ),
        probatio.Optional(CONF_BYTESIZE, default=8): probatio.In([5, 6, 7, 8]),
        probatio.Optional(CONF_METHOD, default="rtu"): SelectSelector(
            SelectSelectorConfig(options=["rtu", "ascii"])
        ),
        probatio.Optional(CONF_PARITY, default="N"): SelectSelector(
            SelectSelectorConfig(options=["E", "O", "N"])
        ),
        probatio.Optional(CONF_STOPBITS, default=1): probatio.In([1, 2]),
        probatio.Optional(CONF_TIMEOUT, default=3): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        ),
    }
)


def _entity_schema(platform: Platform) -> probatio.Schema:
    """Return the simple UI schema for an entity platform."""
    schema: dict[Any, Any] = {
        probatio.Required(CONF_TITLE): str,
        probatio.Required(CONF_ADDRESS): probatio.All(
            probatio.Coerce(int), probatio.Range(min=0)
        ),
        probatio.Optional(CONF_DEVICE_ADDRESS, default=1): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        ),
    }
    if platform in {Platform.SENSOR, Platform.CLIMATE}:
        schema[
            probatio.Optional(CONF_INPUT_TYPE, default=CALL_TYPE_REGISTER_HOLDING)
        ] = SelectSelector(
            SelectSelectorConfig(
                options=[CALL_TYPE_REGISTER_HOLDING, CALL_TYPE_REGISTER_INPUT]
            )
        )
    if platform is Platform.SENSOR:
        schema[probatio.Optional(CONF_DATA_TYPE, default=DataType.INT16)] = (
            SelectSelector(
                SelectSelectorConfig(
                    options=[
                        data_type.value
                        for data_type in DataType
                        if data_type is not DataType.CUSTOM
                    ]
                )
            )
        )
        schema[probatio.Optional(CONF_COUNT)] = probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        )
        schema[probatio.Optional(CONF_UNIT_OF_MEASUREMENT)] = str
    elif platform is Platform.BINARY_SENSOR:
        schema[probatio.Optional(CONF_INPUT_TYPE, default=CALL_TYPE_COIL)] = (
            SelectSelector(
                SelectSelectorConfig(
                    options=[
                        CALL_TYPE_COIL,
                        CALL_TYPE_DISCRETE,
                        CALL_TYPE_REGISTER_HOLDING,
                        CALL_TYPE_REGISTER_INPUT,
                    ]
                )
            )
        )
    elif platform in {Platform.SWITCH, Platform.FAN, Platform.LIGHT}:
        schema[
            probatio.Optional(CONF_WRITE_TYPE, default=CALL_TYPE_REGISTER_HOLDING)
        ] = SelectSelector(
            SelectSelectorConfig(
                options=[
                    CALL_TYPE_REGISTER_HOLDING,
                    CALL_TYPE_COIL,
                    CALL_TYPE_X_COILS,
                    CALL_TYPE_X_REGISTER_HOLDINGS,
                ]
            )
        )
        schema[probatio.Optional(CONF_COMMAND_ON, default=1)] = probatio.All(
            probatio.Coerce(int), probatio.Range(min=0)
        )
        schema[probatio.Optional(CONF_COMMAND_OFF, default=0)] = probatio.All(
            probatio.Coerce(int), probatio.Range(min=0)
        )
    elif platform is Platform.COVER:
        schema[
            probatio.Optional(CONF_INPUT_TYPE, default=CALL_TYPE_REGISTER_HOLDING)
        ] = SelectSelector(
            SelectSelectorConfig(options=[CALL_TYPE_REGISTER_HOLDING, CALL_TYPE_COIL])
        )
    elif platform is Platform.CLIMATE:
        schema[probatio.Required(CONF_TARGET_TEMP)] = probatio.All(
            probatio.Coerce(int), probatio.Range(min=0)
        )
    return probatio.Schema(schema)


def _form_values(entity: dict[str, Any]) -> dict[str, Any]:
    """Convert a stored entity back to form values."""
    values = {**entity, CONF_TITLE: entity[CONF_NAME]}
    # The count of numeric types is set by the validator and rejected as input
    if values.get(CONF_DATA_TYPE) != DataType.STRING:
        values.pop(CONF_COUNT, None)
    if CONF_TARGET_TEMP in values:
        values[CONF_TARGET_TEMP] = values[CONF_TARGET_TEMP][0]
    return values


class ModbusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a Modbus connection config flow."""

    VERSION = 1

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ModbusConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the device subentry flow."""
        return {SUBENTRY_TYPE_DEVICE: ModbusDeviceSubentryFlow}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a Modbus transport."""
        return self.async_show_menu(
            step_id="user", menu_options=[TCP, UDP, RTUOVERTCP, SERIAL]
        )

    async def async_step_tcp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a Modbus TCP connection."""
        return await self._async_step_network(TCP, user_input)

    async def async_step_udp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a Modbus UDP connection."""
        return await self._async_step_network(UDP, user_input)

    async def async_step_rtuovertcp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a Modbus RTU over TCP connection."""
        return await self._async_step_network(RTUOVERTCP, user_input)

    async def async_step_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a Modbus serial connection."""
        if user_input is not None:
            data = {**user_input, CONF_TYPE: SERIAL, CONF_NAME: user_input[CONF_PORT]}
            return await self._async_create_connection(data)
        return self.async_show_form(
            step_id=SERIAL, data_schema=SERIAL_CONNECTION_SCHEMA
        )

    async def _async_step_network(
        self, connection_type: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Configure a network transport."""
        if user_input is not None:
            data = {
                **user_input,
                CONF_TYPE: connection_type,
                CONF_NAME: f"{connection_type} {user_input[CONF_HOST]}:{user_input[CONF_PORT]}",
            }
            return await self._async_create_connection(data)
        return self.async_show_form(
            step_id=connection_type, data_schema=NETWORK_CONNECTION_SCHEMA
        )

    async def _async_create_connection(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Validate and create a connection entry."""
        try:
            normalized = CONFIG_SCHEMA({DOMAIN: [data]})[DOMAIN][0]
        except probatio.Invalid:
            return self.async_show_form(
                step_id=data[CONF_TYPE],
                data_schema=(
                    SERIAL_CONNECTION_SCHEMA
                    if data[CONF_TYPE] == SERIAL
                    else NETWORK_CONNECTION_SCHEMA
                ),
                errors={"base": "invalid_connection"},
            )
        match = {CONF_TYPE: normalized[CONF_TYPE], CONF_PORT: normalized[CONF_PORT]}
        if normalized[CONF_TYPE] == SERIAL:
            match[CONF_PORT] = normalized[CONF_PORT]
        else:
            match[CONF_HOST] = normalized[CONF_HOST]
        self._async_abort_entries_match(match)
        hub = ModbusHub(self.hass, normalized)
        if any(
            hub.endpoint == other.endpoint
            for other in self.hass.data.get(DATA_MODBUS_HUBS, {}).values()
        ):
            return self.async_abort(reason="already_configured")
        if not await hub.async_test_connection():
            return self.async_show_form(
                step_id=normalized[CONF_TYPE],
                data_schema=(
                    SERIAL_CONNECTION_SCHEMA
                    if normalized[CONF_TYPE] == SERIAL
                    else NETWORK_CONNECTION_SCHEMA
                ),
                errors={"base": "cannot_connect"},
            )
        for entry in self._async_current_entries(include_ignore=False):
            other = ModbusHub(self.hass, dict(entry.data))
            if hub.endpoint == other.endpoint:
                return self.async_abort(reason="already_configured")
        names = {
            *self.hass.data.get(DATA_MODBUS_HUBS, {}),
            *(entry.data[CONF_NAME] for entry in self._async_current_entries()),
        }
        base_name = normalized[CONF_NAME]
        index = 1
        while normalized[CONF_NAME] in names:
            index += 1
            normalized[CONF_NAME] = f"{base_name} {index}"
        return self.async_create_entry(title=normalized[CONF_NAME], data=normalized)

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a hub from YAML, already validated by async_setup."""
        existing = next(
            (
                entry
                for entry in self._async_current_entries()
                if entry.source == SOURCE_IMPORT
                and entry.data[CONF_NAME] == import_data[CONF_NAME]
            ),
            None,
        )
        if existing is not None:
            if existing.update_listeners:
                return self.async_update_and_abort(
                    existing, data=import_data, reason="already_configured"
                )
            return self.async_update_reload_and_abort(existing, data=import_data)
        return self.async_create_entry(title=import_data[CONF_NAME], data=import_data)

    @override
    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """Continue directly to adding the first Modbus device."""
        if self.source != SOURCE_USER:
            return result
        subentry_result = await self.hass.config_entries.subentries.async_init(
            (result["result"].entry_id, SUBENTRY_TYPE_DEVICE),
            context=SubentryFlowContext(source=SOURCE_USER),
        )
        result["next_flow"] = (
            FlowType.CONFIG_SUBENTRIES_FLOW,
            subentry_result["flow_id"],
        )
        return result


class ModbusDeviceSubentryFlow(ConfigSubentryFlow):
    """Configure a device entity on a Modbus connection."""

    def __init__(self) -> None:
        """Initialize the device flow."""
        self._name = ""
        self._entities: list[dict[str, Any]] = []
        self._index: int | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Name the device."""
        if async_is_yaml_managed(self.hass, self._get_entry()):
            return self.async_abort(reason="yaml_managed")
        if user_input is not None:
            self._name = user_input[CONF_TITLE]
            return await self.async_step_platform()
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({probatio.Required(CONF_TITLE): str}),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add entities to an existing device."""
        if async_is_yaml_managed(self.hass, self._get_entry()):
            return self.async_abort(reason="yaml_managed")
        subentry = self._get_reconfigure_subentry()
        self._name = subentry.title
        self._entities = list(subentry.data[CONF_ENTITIES])
        return self.async_show_menu(
            step_id="reconfigure", menu_options=["platform", "edit"]
        )

    async def async_step_platform(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose an entity platform."""
        return self.async_show_menu(
            step_id="platform",
            menu_options=[platform.value for platform in PLATFORM_SCHEMAS],
        )

    def _async_step_platform(
        self, platform: Platform, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Validate and store a platform entity."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entity_input = dict(user_input)
            entity_input[CONF_NAME] = entity_input.pop(CONF_TITLE)
            try:
                data = PLATFORM_SCHEMAS[platform](entity_input)
            except probatio.Invalid:
                errors["base"] = "invalid_device"
            else:
                entity = {CONF_ENTITY_PLATFORM: platform.value, **data}
                if self._index is None:
                    entity[CONF_UNIQUE_ID] = ulid_now()
                    self._entities.append(entity)
                else:
                    entity[CONF_UNIQUE_ID] = self._entities[self._index][CONF_UNIQUE_ID]
                    self._entities[self._index] = entity
                    self._index = None
                return self._show_next_menu()
        schema = _entity_schema(platform)
        values = user_input
        if values is None and self._index is not None:
            values = _form_values(self._entities[self._index])
        if values is not None:
            schema = self.add_suggested_values_to_schema(schema, values)
        return self.async_show_form(
            step_id=platform.value, data_schema=schema, errors=errors
        )

    async def async_step_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose the entity to edit."""
        if user_input is not None:
            self._index = int(user_input[CONF_ENTITIES])
            platform = Platform(self._entities[self._index][CONF_ENTITY_PLATFORM])
            return self._async_step_platform(platform, None)
        options = [
            SelectOptionDict(
                value=str(index),
                label=f"{entity[CONF_NAME]} ({entity[CONF_ENTITY_PLATFORM]})",
            )
            for index, entity in enumerate(self._entities)
        ]
        return self.async_show_form(
            step_id="edit",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_ENTITIES): SelectSelector(
                        SelectSelectorConfig(options=options)
                    )
                }
            ),
        )

    async def async_step_next(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add another entity or finish."""
        return self._show_next_menu()

    def _show_next_menu(self) -> SubentryFlowResult:
        """Show the menu after adding an entity."""
        return self.async_show_menu(step_id="next", menu_options=["platform", "finish"])

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Save the device."""
        data = {CONF_ENTITIES: self._entities}
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=self._name,
                data=data,
            )
        return self.async_create_entry(title=self._name, data=data)

    async def async_step_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a sensor."""
        return self._async_step_platform(Platform.SENSOR, user_input)

    async def async_step_binary_sensor(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a binary sensor."""
        return self._async_step_platform(Platform.BINARY_SENSOR, user_input)

    async def async_step_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a switch."""
        return self._async_step_platform(Platform.SWITCH, user_input)

    async def async_step_light(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a light."""
        return self._async_step_platform(Platform.LIGHT, user_input)

    async def async_step_fan(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a fan."""
        return self._async_step_platform(Platform.FAN, user_input)

    async def async_step_cover(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a cover."""
        return self._async_step_platform(Platform.COVER, user_input)

    async def async_step_climate(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Configure a climate entity."""
        return self._async_step_platform(Platform.CLIMATE, user_input)
