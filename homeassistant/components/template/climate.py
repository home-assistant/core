"""Support for Template climates."""

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Self, override

import probatio

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ENTITY_ID_FORMAT,
    ClimateEntity,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_NAME,
    CONF_TEMPERATURE_UNIT,
    PRECISION_HALVES,
    PRECISION_TENTHS,
    PRECISION_WHOLE,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util.unit_conversion import TemperatureConverter

from . import validators as tcv
from .const import DEFAULT_NAMES, DOMAIN
from .coordinator import TriggerUpdateCoordinator
from .entity import AbstractTemplateEntity
from .helpers import (
    async_setup_template_entry,
    async_setup_template_platform,
    async_setup_template_preview,
)
from .schemas import (
    TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA,
    TEMPLATE_ENTITY_OPTIMISTIC_SCHEMA,
    make_template_entity_common_schema,
)
from .template_entity import TemplateEntity
from .trigger_entity import TriggerEntity

DEFAULT_NAME = DEFAULT_NAMES[Platform.CLIMATE]

CONF_CURRENT_HUMIDITY = "current_humidity"
CONF_CURRENT_TEMPERATURE = "current_temperature"
CONF_FAN_MODE = "fan_mode"
CONF_FAN_MODES = "fan_modes"
CONF_HVAC_ACTION = "hvac_action"
CONF_HVAC_MODE = "hvac_mode"
CONF_HVAC_MODES = "hvac_modes"
CONF_MAX_HUMIDITY = "max_humidity"
CONF_MAX_TEMPERATURE = "max_temperature"
CONF_MIN_HUMIDITY = "min_humidity"
CONF_MIN_TEMPERATURE = "min_temperature"
CONF_PRECISION = "precision"
CONF_PRESET_MODE = "preset_mode"
CONF_PRESET_MODES = "preset_modes"
CONF_SWING_HORIZONTAL_MODE = "swing_horizontal_mode"
CONF_SWING_HORIZONTAL_MODES = "swing_horizontal_modes"
CONF_SWING_MODE = "swing_mode"
CONF_SWING_MODES = "swing_modes"
CONF_TARGET_HUMIDITY = "target_humidity"
CONF_TARGET_HUMIDITY_STEP = "target_humidity_step"
CONF_TARGET_TEMPERATURE = "target_temperature"
CONF_TARGET_TEMPERATURE_HIGH = "target_temperature_high"
CONF_TARGET_TEMPERATURE_LOW = "target_temperature_low"
CONF_TARGET_TEMPERATURE_STEP = "target_temperature_step"

SET_FAN_MODE_ACTION = "set_fan_mode"
SET_HUMIDITY_ACTION = "set_humidity"
SET_HVAC_MODE_ACTION = "set_hvac_mode"
SET_PRESET_MODE_ACTION = "set_preset_mode"
SET_SWING_HORIZONTAL_MODE_ACTION = "set_swing_horizontal_mode"
SET_SWING_MODE_ACTION = "set_swing_mode"
SET_TEMPERATURE_ACTION = "set_temperature"

SCRIPT_FIELDS = (
    SET_FAN_MODE_ACTION,
    SET_HUMIDITY_ACTION,
    SET_HVAC_MODE_ACTION,
    SET_PRESET_MODE_ACTION,
    SET_SWING_HORIZONTAL_MODE_ACTION,
    SET_SWING_MODE_ACTION,
    SET_TEMPERATURE_ACTION,
)


_BLOCKED_ATTRIBUTES = tcv.BlockedTemplateAttributes(
    attributes=(ClimateEntityCapabilityAttribute, ClimateEntityStateAttribute)
)


def _round_to_step(value: float, step: float) -> float:
    """Round a temperature to the nearest step using half-up midpoint handling."""
    decimal_value = Decimal(str(value))
    decimal_step = Decimal(str(step))
    return float(
        (decimal_value / decimal_step).quantize(0, ROUND_HALF_UP) * decimal_step
    )


CLIMATE_COMMON_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_CURRENT_HUMIDITY): cv.template,
        probatio.Optional(CONF_CURRENT_TEMPERATURE): cv.template,
        probatio.Optional(CONF_FAN_MODE): cv.template,
        probatio.Optional(CONF_FAN_MODES): cv.template,
        probatio.Optional(CONF_HVAC_ACTION): cv.template,
        probatio.Optional(CONF_HVAC_MODE): cv.template,
        probatio.Required(CONF_HVAC_MODES): cv.template,
        probatio.Optional(CONF_MAX_HUMIDITY): probatio.Coerce(int),
        probatio.Optional(CONF_MAX_TEMPERATURE): probatio.Coerce(float),
        probatio.Optional(CONF_MIN_HUMIDITY): probatio.Coerce(int),
        probatio.Optional(CONF_MIN_TEMPERATURE): probatio.Coerce(float),
        probatio.Optional(CONF_PRECISION): probatio.Any(
            PRECISION_HALVES, PRECISION_TENTHS, PRECISION_WHOLE
        ),
        probatio.Optional(CONF_PRESET_MODE): cv.template,
        probatio.Optional(CONF_PRESET_MODES): cv.template,
        probatio.Optional(CONF_SWING_MODE): cv.template,
        probatio.Optional(CONF_SWING_MODES): cv.template,
        probatio.Optional(CONF_SWING_HORIZONTAL_MODE): cv.template,
        probatio.Optional(CONF_SWING_HORIZONTAL_MODES): cv.template,
        probatio.Optional(CONF_TARGET_HUMIDITY): cv.template,
        probatio.Optional(CONF_TARGET_HUMIDITY_STEP): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1)
        ),
        probatio.Inclusive(
            CONF_TARGET_TEMPERATURE_HIGH, "temperature_limits"
        ): cv.template,
        probatio.Inclusive(
            CONF_TARGET_TEMPERATURE_LOW, "temperature_limits"
        ): cv.template,
        probatio.Optional(CONF_TARGET_TEMPERATURE_STEP): probatio.All(
            probatio.Coerce(float), probatio.Range(min=PRECISION_TENTHS)
        ),
        probatio.Optional(CONF_TARGET_TEMPERATURE): cv.template,
        probatio.Optional(CONF_TEMPERATURE_UNIT): probatio.In(
            TemperatureConverter.VALID_UNITS
        ),
        probatio.Optional(SET_FAN_MODE_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(SET_HUMIDITY_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Required(SET_HVAC_MODE_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(SET_PRESET_MODE_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(SET_SWING_HORIZONTAL_MODE_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(SET_SWING_MODE_ACTION): cv.SCRIPT_SCHEMA,
        probatio.Optional(SET_TEMPERATURE_ACTION): cv.SCRIPT_SCHEMA,
    },
)

_CLIMATE_VALIDATION = (
    tcv.inclusive_group("fan_mode", CONF_FAN_MODE, CONF_FAN_MODES, SET_FAN_MODE_ACTION),
    tcv.inclusive_group(
        "preset_mode", CONF_PRESET_MODE, CONF_PRESET_MODES, SET_PRESET_MODE_ACTION
    ),
    tcv.inclusive_group(
        "swing_mode", CONF_SWING_MODE, CONF_SWING_MODES, SET_SWING_MODE_ACTION
    ),
    tcv.inclusive_group(
        "swing_horizontal_mode",
        CONF_SWING_HORIZONTAL_MODE,
        CONF_SWING_HORIZONTAL_MODES,
        SET_SWING_HORIZONTAL_MODE_ACTION,
    ),
    tcv.requires_option(CONF_TARGET_HUMIDITY, SET_HUMIDITY_ACTION),
    tcv.requires_option(CONF_TARGET_TEMPERATURE, SET_TEMPERATURE_ACTION),
    tcv.requires_option(CONF_TARGET_TEMPERATURE_HIGH, SET_TEMPERATURE_ACTION),
    tcv.requires_option(CONF_TARGET_TEMPERATURE_LOW, SET_TEMPERATURE_ACTION),
)


CLIMATE_YAML_SCHEMA = probatio.All(
    CLIMATE_COMMON_SCHEMA.extend(TEMPLATE_ENTITY_OPTIMISTIC_SCHEMA).extend(
        make_template_entity_common_schema(
            CLIMATE_DOMAIN,
            DEFAULT_NAME,
            _BLOCKED_ATTRIBUTES,
        ).schema
    ),
    *_CLIMATE_VALIDATION,
)

CLIMATE_CONFIG_ENTRY_SCHEMA = probatio.All(
    CLIMATE_COMMON_SCHEMA.extend(TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA.schema),
    *_CLIMATE_VALIDATION,
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the template climates."""
    await async_setup_template_platform(
        hass,
        CLIMATE_DOMAIN,
        config,
        StateClimateEntity,
        TriggerClimateEntity,
        async_add_entities,
        discovery_info,
        script_options=SCRIPT_FIELDS,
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
        StateClimateEntity,
        CLIMATE_CONFIG_ENTRY_SCHEMA,
        script_options=SCRIPT_FIELDS,
    )


@callback
def async_create_preview_climate(
    hass: HomeAssistant, name: str, config: dict[str, Any]
) -> StateClimateEntity:
    """Create a preview."""
    return async_setup_template_preview(
        hass,
        name,
        config,
        StateClimateEntity,
        CLIMATE_CONFIG_ENTRY_SCHEMA,
    )


def _string_to_list(result: str) -> list[str]:
    for char in "()[] ":
        result = result.replace(char, "")
    return list(result.split(","))


def hvac_modes_list(
    entity: AbstractTemplateClimate,
) -> Callable[[Any], list[HVACMode] | None]:
    """Convert the result to a list of numbers that represent hvac modes."""

    expected = f"expected a list of hvac modes: [{', '.join([str(item) for item in HVACMode])}]"

    def convert(result: Any) -> list[HVACMode] | None:
        if tcv.check_result_for_none(result):
            return []

        if isinstance(result, str):
            with contextlib.suppress(ValueError):
                result = _string_to_list(result)

        if isinstance(result, (list, tuple)) and all(
            isinstance(value, str) for value in result
        ):
            validated = []
            invalid = []
            for item in result:
                if item in HVACMode:
                    validated.append(HVACMode(item))
                else:
                    invalid.append(item)

            if invalid:
                tcv.log_validation_result_error(
                    entity, CONF_HVAC_MODES, result, expected
                )

            return validated

        tcv.log_validation_result_error(entity, CONF_HVAC_MODES, result, expected)
        return []

    return convert


@dataclass(kw_only=True)
class ClimateExtraStoredData(ExtraStoredData):
    """Object to hold extra stored data."""

    current_humidity: float | None
    current_temperature: float | None
    fan_mode: str | None
    fan_modes: list[str] | None
    hvac_action: HVACAction | None
    hvac_mode: HVACMode | None
    hvac_modes: list[HVACMode] | None
    preset_mode: str | None
    preset_modes: list[str] | None
    swing_mode: str | None
    swing_modes: list[str] | None
    swing_horizontal_mode: str | None
    swing_horizontal_modes: list[str] | None
    target_humidity: float | None = None
    target_temperature_high: float | None
    target_temperature_low: float | None
    target_temperature: float | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return {
            "current_humidity": self.current_humidity,
            "current_temperature": self.current_temperature,
            "fan_mode": self.fan_mode,
            "fan_modes": self.fan_modes,
            "hvac_action": self.hvac_action.value if self.hvac_action else None,
            "hvac_mode": self.hvac_mode.value if self.hvac_mode else None,
            "hvac_modes": (
                [mode.value for mode in self.hvac_modes] if self.hvac_modes else None
            ),
            "preset_mode": self.preset_mode,
            "preset_modes": self.preset_modes,
            "swing_mode": self.swing_mode,
            "swing_modes": self.swing_modes,
            "swing_horizontal_mode": self.swing_horizontal_mode,
            "swing_horizontal_modes": self.swing_horizontal_modes,
            "target_humidity": self.target_humidity,
            "target_temperature_high": self.target_temperature_high,
            "target_temperature_low": self.target_temperature_low,
            "target_temperature": self.target_temperature,
        }

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize a stored state from a dict."""

        try:
            hvac_action: HVACAction | None = None
            if _hvac_action := restored["hvac_action"]:
                hvac_action = HVACAction(_hvac_action)

            hvac_mode: HVACMode | None = None
            if _hvac_mode := restored["hvac_mode"]:
                hvac_mode = HVACMode(_hvac_mode)

            hvac_modes: list[HVACMode] | None = None
            if _hvac_modes := restored["hvac_modes"]:
                hvac_modes = [HVACMode(item) for item in _hvac_modes]

            return cls(
                current_humidity=restored["current_humidity"],
                current_temperature=restored["current_temperature"],
                fan_mode=restored["fan_mode"],
                fan_modes=restored["fan_modes"],
                hvac_action=hvac_action,
                hvac_mode=hvac_mode,
                hvac_modes=hvac_modes,
                preset_mode=restored["preset_mode"],
                preset_modes=restored["preset_modes"],
                swing_mode=restored["swing_mode"],
                swing_modes=restored["swing_modes"],
                swing_horizontal_mode=restored["swing_horizontal_mode"],
                swing_horizontal_modes=restored["swing_horizontal_modes"],
                target_humidity=restored["target_humidity"],
                target_temperature_high=restored["target_temperature_high"],
                target_temperature_low=restored["target_temperature_low"],
                target_temperature=restored["target_temperature"],
            )
        except KeyError, ValueError:
            return None


class AbstractTemplateClimate(AbstractTemplateEntity, ClimateEntity, RestoreEntity):
    """Representation of template climate features."""

    _entity_id_format = ENTITY_ID_FORMAT
    _optimistic_entity = True
    _state_option = CONF_HVAC_MODE
    _restore_state_extra_data = ClimateExtraStoredData
    _restore_state_properties = ("_attr_hvac_mode",)
    _blocked_attributes = _BLOCKED_ATTRIBUTES

    # The super init is not called because TemplateEntity
    # and TriggerEntity will call
    # AbstractTemplateEntity.__init__. This ensures that
    # the __init__ on AbstractTemplateEntity is not
    # called twice.
    def __init__(  # pylint: disable=super-init-not-called
        self, hass: HomeAssistant, name: str, config: dict[str, Any]
    ) -> None:
        """Initialize the features."""

        self._attr_native_temperature_unit = (
            config.get(CONF_TEMPERATURE_UNIT) or hass.config.units.temperature_unit
        )
        self._attr_target_humidity_step = config.get(CONF_TARGET_HUMIDITY_STEP)
        self._attr_target_temperature_step = config.get(CONF_TARGET_TEMPERATURE_STEP)

        # Only set these options when it exists in the configuration in order
        # to properly use default values set by the upstream class.
        for attr, option in (
            ("_attr_max_temp", CONF_MAX_TEMPERATURE),
            ("_attr_min_temp", CONF_MIN_TEMPERATURE),
            ("_attr_max_humidity", CONF_MAX_HUMIDITY),
            ("_attr_min_humidity", CONF_MIN_HUMIDITY),
            ("_attr_precision", CONF_PRECISION),
        ):
            if (option_value := config.get(option)) is not None:
                setattr(self, attr, option_value)

        self._attr_hvac_mode = None
        self._attr_hvac_modes = []
        self._attr_fan_mode = None
        self._attr_fan_modes = None
        self._attr_preset_mode = None
        self._attr_preset_modes = None
        self._attr_swing_mode = None
        self._attr_swing_modes = None
        self._attr_swing_horizontal_mode = None
        self._attr_swing_horizontal_modes = None
        self._attr_native_target_temperature_low = None
        self._attr_native_target_temperature_high = None

        self.setup_template(
            CONF_HVAC_MODES,
            "_attr_hvac_modes",
            hvac_modes_list(self),
            self._update_hvac_modes,
            none_on_template_error=False,
        )
        self.setup_state_template(
            "_attr_hvac_mode",
            tcv.item_in_list(self, CONF_HVAC_MODE, "_attr_hvac_modes", CONF_HVAC_MODES),
            self._update_hvac_mode,
        )
        self.setup_template(
            CONF_HVAC_ACTION,
            "_attr_hvac_action",
            tcv.strenum(self, CONF_HVAC_ACTION, HVACAction),
        )
        self.add_assumed_attribute(
            "_attr_hvac_action", CONF_HVAC_ACTION, SET_HVAC_MODE_ACTION
        )

        self.setup_template(
            CONF_CURRENT_TEMPERATURE,
            "_attr_native_current_temperature",
            tcv.number(self, CONF_CURRENT_TEMPERATURE),
        )

        for option, attr in (
            (
                CONF_TARGET_TEMPERATURE,
                "_attr_native_target_temperature",
            ),
            (CONF_TARGET_TEMPERATURE_LOW, "_attr_native_target_temperature_low"),
            (CONF_TARGET_TEMPERATURE_HIGH, "_attr_native_target_temperature_high"),
        ):
            self.setup_template(
                option,
                attr,
                tcv.number(self, option, self.min_temp, self.max_temp),
                on_update=self._update_target_temperature(attr),
            )
            self.add_assumed_attribute(attr, option, SET_TEMPERATURE_ACTION)

        self.setup_template(
            CONF_TARGET_HUMIDITY,
            "_attr_target_humidity",
            tcv.number(
                self,
                CONF_TARGET_HUMIDITY,
                self._attr_min_humidity,
                self._attr_max_humidity,
                int,
            ),
            self._update_target_humidity,
        )
        self.add_assumed_attribute(
            "_attr_target_humidity", CONF_TARGET_HUMIDITY, SET_HUMIDITY_ACTION
        )
        self.setup_template(
            CONF_CURRENT_HUMIDITY,
            "_attr_current_humidity",
            tcv.number(self, CONF_CURRENT_HUMIDITY, 0, 100, int),
        )

        self.setup_template(
            CONF_FAN_MODES,
            "_attr_fan_modes",
            tcv.list_of_strings(self, CONF_FAN_MODES),
        )
        self.setup_template(
            CONF_FAN_MODE,
            "_attr_fan_mode",
            tcv.item_in_list(
                self,
                CONF_FAN_MODE,
                "_attr_fan_modes",
                CONF_FAN_MODES,
                stringify_result=True,
            ),
        )
        self.add_assumed_attribute("_attr_fan_mode", CONF_FAN_MODE, SET_FAN_MODE_ACTION)

        self.setup_template(
            CONF_SWING_MODES,
            "_attr_swing_modes",
            tcv.list_of_strings(self, CONF_SWING_MODES),
        )
        self.setup_template(
            CONF_SWING_MODE,
            "_attr_swing_mode",
            tcv.item_in_list(
                self,
                CONF_SWING_MODE,
                "_attr_swing_modes",
                CONF_SWING_MODES,
                stringify_result=True,
            ),
        )
        self.add_assumed_attribute(
            "_attr_swing_mode", CONF_SWING_MODE, SET_SWING_MODE_ACTION
        )

        self.setup_template(
            CONF_SWING_HORIZONTAL_MODES,
            "_attr_swing_horizontal_modes",
            tcv.list_of_strings(self, CONF_SWING_HORIZONTAL_MODES),
        )
        self.setup_template(
            CONF_SWING_HORIZONTAL_MODE,
            "_attr_swing_horizontal_mode",
            tcv.item_in_list(
                self,
                CONF_SWING_HORIZONTAL_MODE,
                "_attr_swing_horizontal_modes",
                CONF_SWING_HORIZONTAL_MODES,
                stringify_result=True,
            ),
        )
        self.add_assumed_attribute(
            "_attr_swing_horizontal_mode",
            CONF_SWING_HORIZONTAL_MODE,
            SET_SWING_HORIZONTAL_MODE_ACTION,
        )

        self.setup_template(
            CONF_PRESET_MODES,
            "_attr_preset_modes",
            tcv.list_of_strings(self, CONF_PRESET_MODES),
        )
        self.setup_template(
            CONF_PRESET_MODE,
            "_attr_preset_mode",
            tcv.item_in_list(
                self,
                CONF_PRESET_MODE,
                "_attr_preset_modes",
                CONF_PRESET_MODES,
                stringify_result=True,
            ),
        )
        self.add_assumed_attribute(
            "_attr_preset_mode", CONF_PRESET_MODE, SET_PRESET_MODE_ACTION
        )

        self._attr_supported_features = ClimateEntityFeature(0)
        for action_id, supported_feature in (
            (SET_FAN_MODE_ACTION, ClimateEntityFeature.FAN_MODE),
            (SET_HUMIDITY_ACTION, ClimateEntityFeature.TARGET_HUMIDITY),
            (SET_HVAC_MODE_ACTION, 0),
            (SET_PRESET_MODE_ACTION, ClimateEntityFeature.PRESET_MODE),
            (
                SET_SWING_HORIZONTAL_MODE_ACTION,
                ClimateEntityFeature.SWING_HORIZONTAL_MODE,
            ),
            (SET_SWING_MODE_ACTION, ClimateEntityFeature.SWING_MODE),
            (SET_TEMPERATURE_ACTION, ClimateEntityFeature.TARGET_TEMPERATURE),
        ):
            if (action_config := self._config.get(action_id)) is not None:
                self.add_script(action_id, action_config, name, DOMAIN)
                self._attr_supported_features |= supported_feature

        if (
            (
                CONF_TARGET_TEMPERATURE_HIGH in self._templates
                and CONF_TARGET_TEMPERATURE_LOW in self._templates
            )
            or (
                CONF_TARGET_TEMPERATURE_HIGH in self._assumed_attributes
                and CONF_TARGET_TEMPERATURE_LOW in self._assumed_attributes
            )
        ) and SET_TEMPERATURE_ACTION in self._action_scripts:
            self._attr_supported_features |= (
                ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            )

    def _update_hvac_mode(self, render) -> None:
        if render is None:
            self._attr_hvac_mode = None
            return

        self._attr_hvac_mode = HVACMode(render)

    def _update_hvac_modes(self, render) -> None:

        if isinstance(render, TemplateError):
            self._attr_hvac_modes = []
            return

        if HVACMode.OFF in render:
            self._attr_supported_features |= ClimateEntityFeature.TURN_OFF
        else:
            self._attr_supported_features &= ~ClimateEntityFeature.TURN_OFF

        if any(
            mode in render
            for mode in (HVACMode.HEAT_COOL, HVACMode.HEAT, HVACMode.COOL)
        ) or (
            len(render) == 2
            and HVACMode.OFF in render
            and any(mode != HVACMode.OFF for mode in render)
        ):
            self._attr_supported_features |= ClimateEntityFeature.TURN_ON
        else:
            self._attr_supported_features &= ~ClimateEntityFeature.TURN_ON

        self._attr_hvac_modes = render

    def _round_temperature_value(self, value: Any) -> float:
        if self._attr_target_temperature_step is None:
            return value
        rounded = _round_to_step(float(value), self._attr_target_temperature_step)
        return min(self.max_temp, max(self.min_temp, rounded))

    def _update_target_temperature(self, attr: str) -> Callable[[Any], None]:
        def update(result: Any) -> None:
            if result is None:
                setattr(self, attr, None)
                return

            value = self._round_temperature_value(result)
            setattr(self, attr, value)

        return update

    def _round_humidity_value(self, value: Any) -> int:
        result = (
            value
            if self._attr_target_humidity_step is None
            else int(
                _round_to_step(
                    float(value) / 10.0, self._attr_target_humidity_step / 10.0
                )
                * 10.0
            )
        )
        return int(min(self.max_humidity, max(self.min_humidity, result)))

    def _update_target_humidity(
        self,
        result,
    ) -> None:
        if result is None:
            self._attr_target_humidity = None
            return

        self._attr_target_humidity = self._round_humidity_value(result)

    async def _async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if script := self._action_scripts.get(SET_HVAC_MODE_ACTION):
            await self.async_run_script(
                script,
                run_variables={"hvac_mode": hvac_mode},
                context=self._context,
            )

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        await self._async_set_hvac_mode(hvac_mode)

        if self._attr_assumed_state:
            self._attr_hvac_mode = hvac_mode
            self.async_write_ha_state()

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode."""
        if script := self._action_scripts.get(SET_PRESET_MODE_ACTION):
            await self.async_run_script(
                script,
                run_variables={"preset_mode": preset_mode},
                context=self._context,
            )

        self.write_assumed_attribute(CONF_PRESET_MODE, preset_mode)

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set the fan mode."""
        if script := self._action_scripts.get(SET_FAN_MODE_ACTION):
            await self.async_run_script(
                script,
                run_variables={"fan_mode": fan_mode},
                context=self._context,
            )

        self.write_assumed_attribute(CONF_FAN_MODE, fan_mode)

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set the swing mode."""
        if script := self._action_scripts.get(SET_SWING_MODE_ACTION):
            await self.async_run_script(
                script,
                run_variables={"swing_mode": swing_mode},
                context=self._context,
            )

        self.write_assumed_attribute(CONF_SWING_MODE, swing_mode)

    @override
    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        """Set the swing horizontal mode."""
        if script := self._action_scripts.get(SET_SWING_HORIZONTAL_MODE_ACTION):
            await self.async_run_script(
                script,
                run_variables={"swing_horizontal_mode": swing_horizontal_mode},
                context=self._context,
            )

        self.write_assumed_attribute(CONF_SWING_HORIZONTAL_MODE, swing_horizontal_mode)

    @override
    async def async_set_humidity(self, humidity: int) -> None:
        """Set the target humidity."""
        rounded = self._round_humidity_value(humidity)
        if script := self._action_scripts.get(SET_HUMIDITY_ACTION):
            await self.async_run_script(
                script,
                run_variables={"humidity": rounded},
                context=self._context,
            )

        self.write_assumed_attribute(CONF_TARGET_HUMIDITY, rounded)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set one or more target temperatures."""
        common_params: dict[str, Any] = {
            "temperature": None,
            "target_temp_high": None,
            "target_temp_low": None,
            "hvac_mode": None,
        }
        write_state = False

        breadcrumb = f"{SET_TEMPERATURE_ACTION} {ClimateServiceArgument.HVAC_MODE}"
        if (hvac_value := kwargs.get(ClimateServiceArgument.HVAC_MODE)) and (
            hvac_mode := tcv.strenum(self, breadcrumb, HVACMode)(hvac_value)
        ) is not None:
            self._valid_mode_or_raise("hvac", hvac_mode, self.hvac_modes)
            common_params["hvac_mode"] = hvac_mode
            await self._async_set_hvac_mode(HVACMode(hvac_mode))
            if self._attr_assumed_state:
                self._attr_hvac_mode = hvac_mode
                write_state = True

        updates = []
        for option, attr, param in (
            (
                CONF_TARGET_TEMPERATURE,
                ClimateServiceArgument.TEMPERATURE,
                "temperature",
            ),
            (
                CONF_TARGET_TEMPERATURE_HIGH,
                ClimateServiceArgument.TARGET_TEMP_HIGH,
                "target_temp_high",
            ),
            (
                CONF_TARGET_TEMPERATURE_LOW,
                ClimateServiceArgument.TARGET_TEMP_LOW,
                "target_temp_low",
            ),
        ):
            if (value := kwargs.get(attr)) is not None and (
                validated := tcv.number(
                    self,
                    f"{SET_TEMPERATURE_ACTION} {attr}",
                    self.min_temp,
                    self.max_temp,
                )(value)
            ) is not None:
                rounded = self._round_temperature_value(validated)
                common_params[param] = rounded
                updates.append((option, rounded))

        if script := self._action_scripts.get(SET_TEMPERATURE_ACTION):
            await self.async_run_script(
                script,
                run_variables=common_params,
                context=self._context,
            )

            for option, value in updates:
                if self.update_assumed_attribute(option, value):
                    write_state = True

        if write_state:
            self.async_write_ha_state()

    @property
    @override
    def extra_restore_state_data(self) -> ClimateExtraStoredData:
        """Return climate specific state data to be restored."""
        return ClimateExtraStoredData(
            current_humidity=self._attr_current_humidity,
            current_temperature=self._attr_native_current_temperature,
            fan_mode=self._attr_fan_mode,
            fan_modes=self._attr_fan_modes,
            hvac_action=self._attr_hvac_action,
            hvac_mode=self._attr_hvac_mode,
            hvac_modes=self._attr_hvac_modes,
            preset_mode=self._attr_preset_mode,
            preset_modes=self._attr_preset_modes,
            swing_mode=self._attr_swing_mode,
            swing_modes=self._attr_swing_modes,
            swing_horizontal_mode=self._attr_swing_horizontal_mode,
            swing_horizontal_modes=self._attr_swing_horizontal_modes,
            target_humidity=self._attr_target_humidity,
            target_temperature_high=self._attr_native_target_temperature_high,
            target_temperature_low=self._attr_native_target_temperature_low,
            target_temperature=self._attr_native_target_temperature,
        )

    @override
    def restore_extra_data(self, extra_data: ClimateExtraStoredData) -> None:
        """Restore the extra data."""
        if self.option_restorable(CONF_CURRENT_HUMIDITY):
            self._attr_current_humidity = extra_data.current_humidity
        if self.option_restorable(CONF_CURRENT_TEMPERATURE):
            self._attr_native_current_temperature = extra_data.current_temperature
        self._attr_fan_mode = extra_data.fan_mode
        self._attr_fan_modes = extra_data.fan_modes
        # No action updates the assumed hvac_action, it requires its template
        if CONF_HVAC_ACTION in self._config:
            self._attr_hvac_action = extra_data.hvac_action
        self._attr_hvac_mode = extra_data.hvac_mode
        self._update_hvac_modes(extra_data.hvac_modes or [])
        self._attr_preset_mode = extra_data.preset_mode
        self._attr_preset_modes = extra_data.preset_modes
        self._attr_swing_mode = extra_data.swing_mode
        self._attr_swing_modes = extra_data.swing_modes
        self._attr_swing_horizontal_mode = extra_data.swing_horizontal_mode
        self._attr_swing_horizontal_modes = extra_data.swing_horizontal_modes
        self._attr_target_humidity = extra_data.target_humidity
        self._attr_native_target_temperature_high = extra_data.target_temperature_high
        self._attr_native_target_temperature_low = extra_data.target_temperature_low
        self._attr_native_target_temperature = extra_data.target_temperature


class StateClimateEntity(TemplateEntity, AbstractTemplateClimate):
    """Representation of a state-based template climate."""

    _attr_should_poll = False

    def __init__(
        self,
        hass: HomeAssistant,
        config: ConfigType,
        unique_id: str | None,
    ) -> None:
        """Initialize the state-based template climate."""
        TemplateEntity.__init__(self, hass, config, unique_id)
        name = self._attr_name
        if TYPE_CHECKING:
            assert name is not None
        AbstractTemplateClimate.__init__(self, hass, name, config)


class TriggerClimateEntity(TriggerEntity, AbstractTemplateClimate):
    """Representation of a trigger-based template climate."""

    domain = CLIMATE_DOMAIN

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TriggerUpdateCoordinator,
        config: ConfigType,
    ) -> None:
        """Initialize the trigger-based template climate."""
        TriggerEntity.__init__(self, hass, coordinator, config)
        self._attr_name = name = self._rendered.get(CONF_NAME, DEFAULT_NAME)
        AbstractTemplateClimate.__init__(self, hass, name, config)
