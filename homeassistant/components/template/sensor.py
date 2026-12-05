"""Allows the creation of a sensor that breaks out state_attributes."""

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
import logging
from typing import Any, override

import orjson
import probatio

from homeassistant.components.sensor import (
    CONF_STATE_CLASS,
    DEVICE_CLASSES_SCHEMA,
    DOMAIN as SENSOR_DOMAIN,
    ENTITY_ID_FORMAT,
    STATE_CLASSES_SCHEMA,
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorEntityStateAttribute,
    SensorExtraStoredData,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_STATE,
    CONF_UNIT_OF_MEASUREMENT,
    Platform,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.template import RESULT_WRAPPERS
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType, StateType
from homeassistant.util import dt as dt_util

from . import validators as tcv
from .const import DEFAULT_NAMES
from .coordinator import TriggerUpdateCoordinator
from .entity import AbstractTemplateEntity
from .helpers import (
    async_setup_template_entry,
    async_setup_template_platform,
    async_setup_template_preview,
)
from .schemas import (
    TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA,
    make_template_entity_common_schema,
)
from .template_entity import TemplateEntity
from .trigger_entity import TriggerEntity

CONF_LAST_RESET = "last_reset"
DEFAULT_NAME = DEFAULT_NAMES[Platform.SENSOR]


def validate_last_reset(val):
    """Run extra validation checks."""
    if (
        val.get(CONF_LAST_RESET) is not None
        and val.get(CONF_STATE_CLASS) != SensorStateClass.TOTAL
    ):
        raise probatio.Invalid(
            "last_reset is only valid for template sensors with state_class 'total'"
        )

    return val


SENSOR_COMMON_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_STATE): cv.template,
        probatio.Optional(CONF_DEVICE_CLASS): DEVICE_CLASSES_SCHEMA,
        probatio.Optional(CONF_STATE_CLASS): STATE_CLASSES_SCHEMA,
        probatio.Optional(CONF_UNIT_OF_MEASUREMENT): cv.string,
    }
)

_BLOCKED_ATTRIBUTES = tcv.BlockedTemplateAttributes(
    attributes=(SensorEntityCapabilityAttribute, SensorEntityStateAttribute),
    device_class=True,
    allowed_attributes=(SensorEntityCapabilityAttribute.OPTIONS,),
)

SENSOR_YAML_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Optional(CONF_LAST_RESET): cv.template,
        }
    )
    .extend(SENSOR_COMMON_SCHEMA.schema)
    .extend(make_template_entity_common_schema(SENSOR_DOMAIN, DEFAULT_NAME).schema),
    validate_last_reset,
)

SENSOR_CONFIG_ENTRY_SCHEMA = SENSOR_COMMON_SCHEMA.extend(
    TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA.schema
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the template sensors."""
    await async_setup_template_platform(
        hass,
        SENSOR_DOMAIN,
        config,
        StateSensorEntity,
        TriggerSensorEntity,
        async_add_entities,
        discovery_info,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize config entry."""
    await async_setup_template_entry(
        hass,
        config_entry,
        async_add_entities,
        StateSensorEntity,
        SENSOR_CONFIG_ENTRY_SCHEMA,
    )


@callback
def async_create_preview_sensor(
    hass: HomeAssistant, name: str, config: dict[str, Any]
) -> StateSensorEntity:
    """Create a preview sensor."""
    return async_setup_template_preview(
        hass, name, config, StateSensorEntity, SENSOR_CONFIG_ENTRY_SCHEMA
    )


def validate_datetime(
    entity: AbstractTemplateSensor,
    attribute: str,
    resolve_as: SensorDeviceClass,
    **kwargs,
) -> Callable[[Any], datetime | date | None]:
    """Converts the template result into a datetime or date."""

    def convert(result: Any) -> datetime | date | None:
        if resolve_as in (SensorDeviceClass.TIMESTAMP, SensorDeviceClass.UPTIME):
            if isinstance(result, datetime):
                return result

            if (parsed_timestamp := dt_util.parse_datetime(result)) is None:
                tcv.log_validation_result_error(
                    entity, attribute, result, "expected a valid timestamp"
                )
                return None

            if kwargs.get("require_tzinfo", True) and parsed_timestamp.tzinfo is None:
                tcv.log_validation_result_error(
                    entity,
                    attribute,
                    result,
                    "expected a valid timestamp with a timezone",
                )
                return None

            return parsed_timestamp

        if (parsed_date := dt_util.parse_date(result)) is not None:
            return parsed_date

        tcv.log_validation_result_error(
            entity, attribute, result, "expected a valid date"
        )
        return None

    return convert


def _wrap_restored_value(value: Any, render_result: str | None = None) -> Any:
    """Wrap a restored container value so its state renders as before.

    A live template render wraps container results so str() returns the
    original render text, but a restored value is a plain container whose
    str() is the Python repr. Re-wrap it with the saved render text so the
    restored state matches the last rendered state exactly. If no saved
    render text is available, fall back to the JSON serialization (using
    the same orjson options as the to_json filter).
    """
    if (wrapper := RESULT_WRAPPERS.get(type(value))) is None:
        return value
    if render_result is None:
        try:
            render_result = orjson.dumps(
                value,
                option=orjson.OPT_NON_STR_KEYS
                | orjson.OPT_PASSTHROUGH_DATACLASS
                | orjson.OPT_PASSTHROUGH_DATETIME,
            ).decode()
        except (TypeError, ValueError):
            return value
    return wrapper(value, render_result=render_result)


class AbstractTemplateSensor(AbstractTemplateEntity, RestoreSensor):
    """Representation of a template sensor features."""

    _entity_id_format = ENTITY_ID_FORMAT
    _state_option = CONF_STATE
    _restore_state_extra_data = SensorExtraStoredData
    _restore_state_properties = ("_attr_native_value",)
    _blocked_attributes = _BLOCKED_ATTRIBUTES

    # The super init is not called because TemplateEntity
    # and TriggerEntity will call
    # AbstractTemplateEntity.__init__. This ensures that
    # the __init__ on AbstractTemplateEntity is not
    # called twice.
    def __init__(self, config: ConfigType) -> None:  # pylint: disable=super-init-not-called
        """Initialize the features."""
        self._attr_native_unit_of_measurement = config.get(CONF_UNIT_OF_MEASUREMENT)
        self._attr_device_class = config.get(CONF_DEVICE_CLASS)
        self._attr_state_class = config.get(CONF_STATE_CLASS)
        self._attr_last_reset = None
        self._restored_render_text: str | None = None

        self.setup_state_template(
            "_attr_native_value",
            self._validate_state,
        )
        self.setup_template(
            CONF_LAST_RESET,
            "_attr_last_reset",
            validate_datetime(
                self, CONF_LAST_RESET, SensorDeviceClass.TIMESTAMP, require_tzinfo=False
            ),
        )

    def _validate_state(
        self, result: Any
    ) -> StateType | date | datetime | Decimal | None:
        """Validate the state."""
        if self._numeric_state_expected:
            if not isinstance(result, bool) and isinstance(result, (int, float)):
                return result

            return tcv.number(self, CONF_STATE)(result)

        if result is None or self.device_class not in (
            SensorDeviceClass.DATE,
            SensorDeviceClass.TIMESTAMP,
            SensorDeviceClass.UPTIME,
        ):
            return result

        return validate_datetime(self, CONF_STATE, self.device_class)(result)

    @override
    def restore_last_state_state(self, last_state: State) -> bool:
        """Stash the last rendered state text for container restore."""
        # The saved state is the exact last render text, e.g. "['item']"
        # for {{ ['item'] }} and '["item"]' for {{ ... | to_json }}.
        self._restored_render_text = last_state.state
        return True

    @override
    def restore_extra_data(self, extra_data: SensorExtraStoredData) -> None:
        """Restore the extra data."""
        # Do not restore native_unit_of_measurement, this is always pulled from the
        # sensor configuration.
        self._attr_native_value = _wrap_restored_value(
            extra_data.native_value, render_result=self._restored_render_text
        )


class StateSensorEntity(TemplateEntity, AbstractTemplateSensor):
    """Representation of a Template Sensor."""

    _attr_should_poll = False
    _entity_id_format = ENTITY_ID_FORMAT

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        unique_id: str | None,
    ) -> None:
        """Initialize the sensor."""
        TemplateEntity.__init__(self, hass, config, unique_id)
        AbstractTemplateSensor.__init__(self, config)


class TriggerSensorEntity(TriggerEntity, AbstractTemplateSensor):
    """Sensor entity based on trigger data."""

    domain = SENSOR_DOMAIN

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TriggerUpdateCoordinator,
        config: ConfigType,
    ) -> None:
        """Initialize."""
        TriggerEntity.__init__(self, hass, coordinator, config)
        AbstractTemplateSensor.__init__(self, config)
