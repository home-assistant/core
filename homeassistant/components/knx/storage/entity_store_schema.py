"""KNX entity store schema."""

from collections.abc import Hashable
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Annotated, Any, TypedDict

import probatio
from probatio import Key
from xknx.dpt import DPTBase, DPTBinary, DPTNumeric
from xknx.exceptions import ConversionError

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import HVACMode
from homeassistant.components.cover import CoverDeviceClass
from homeassistant.components.number import NumberMode
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.switch import SwitchDeviceClass
from homeassistant.components.text import TextMode
from homeassistant.const import (
    CONF_DEVICE_CLASS,
    CONF_ENTITY_CATEGORY,
    CONF_ENTITY_ID,
    CONF_PLATFORM,
    EntityCategory,
    Platform,
)
from homeassistant.helpers import selector
from homeassistant.helpers.typing import VolDictType

from ..const import (
    DOMAIN,
    SUPPORTED_PLATFORMS_UI,
    ColorTempModes,
    FanZeroMode,
    SelectConf,
)
from ..dpt import get_sensor_enum_dpts, get_supported_dpts, raw_payload_length
from ..validation import (
    entity_category_supported,
    parse_entity_category,
    validate_number_attributes,
    validate_sensor_attributes,
)
from . import dpa
from .const import CONF_AREA, CONF_DATA, CONF_ENTITY, CONF_GA_SEND
from .knx_selector import (
    AllSerializeFirst,
    GroupAddressConfig,
    KNXAreaSelector,
    KnxPayload,
    KnxPayloadSelector,
    KNXSectionFlat,
    KnxSelectOptionsSelector,
    PayloadValue,
    RawPayload,
    RegistryAreaOption,
    SelectOption,
    SyncStateSelector,
    ga,
    group_select,
)

SyncState = Annotated[bool | str | int, SyncStateSelector()]
SyncStateAllowFalse = Annotated[bool | str | int, SyncStateSelector(allow_false=True)]


@dataclass(kw_only=True, slots=True)
class BaseEntityConfig:
    """Common UI configuration of a KNX entity."""

    name: str | None = None
    device_info: str | None = None
    entity_category: Annotated[
        EntityCategory | None, probatio.Coerce(parse_entity_category)
    ] = None


def _name_or_device_required(config: BaseEntityConfig) -> BaseEntityConfig:
    """Require a name, unless the entity is named after its device."""
    if not config.name and config.device_info is None:
        raise probatio.AnyInvalid(
            "One of `Device` or `Name` is required",
            translation_key="name_or_device_required",
        )
    return config


def base_entity_schema(platform: Platform) -> probatio.All:
    """Return the base entity schema for a platform."""
    return probatio.All(
        probatio.DataclassSchema(
            BaseEntityConfig,
            {CONF_ENTITY_CATEGORY: entity_category_supported(platform)},
        ),
        _name_or_device_required,
    )


@dataclass(kw_only=True, slots=True)
class KnxEntityData[KnxT]:
    """Validated UI entity data: the common `entity` and the platform `knx` part."""

    entity: BaseEntityConfig
    knx: KnxT


def _to_entity_data(data: dict[str, Any]) -> KnxEntityData[Any]:
    return KnxEntityData(entity=data[CONF_ENTITY], knx=data[DOMAIN])


@dataclass(kw_only=True, slots=True)
class BinarySensorKnxConfig:
    """UI configuration of a KNX binary sensor."""

    ga_sensor: Annotated[
        GroupAddressConfig,
        ga(
            write=False,
            state_required=True,
            valid_dpt="1",
            dpa_state=[
                dpa.FB343.WINDOW_STATUS,
                dpa.FB344.DEW_POINT_STATUS,
                dpa.FB345.PRESENCE_STATUS,
                dpa.FB802.WIND_ALARM,
                dpa.FB803.RAIN_ALARM,
                dpa.FB804.FROST_ALARM,
                dpa.FB1002.IN_ALARM,
                dpa.FB1014.DIGITAL_INPUT_VALUE,
                dpa.FB1021.LOCK,
            ],
        ),
    ]
    invert: Annotated[bool, selector.BooleanSelector()] = False
    section_advanced_options: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ignore_internal_state: Annotated[bool, selector.BooleanSelector()] = False
    context_timeout: Annotated[
        float | None,
        probatio.Maybe(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=10, step=0.1, unit_of_measurement="s"
                )
            )
        ),
    ] = None
    reset_after: Annotated[
        float | None,
        probatio.Maybe(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=600, step=0.1, unit_of_measurement="s"
                )
            )
        ),
    ] = None
    sync_state: Annotated[SyncStateAllowFalse, Key(required=True)] = True


BINARY_SENSOR_KNX_SCHEMA = probatio.DataclassSchema(BinarySensorKnxConfig)


@dataclass(kw_only=True, slots=True)
class ButtonKnxConfig:
    """UI configuration of a KNX button."""

    ga_send: Annotated[
        GroupAddressConfig,
        ga(
            state=False,
            write_required=True,
            passive=False,
            dpt=["numeric", "enum", "complex", "string"],
            dpt_required=False,  # for raw payload support
        ),
    ]
    data: Annotated[
        KnxPayload, probatio.Coerce(KnxPayloadSelector(ga_path=CONF_GA_SEND))
    ]


def _button_payload_matches_dpt(config: ButtonKnxConfig) -> ButtonKnxConfig:
    """Validate the payload against the configured DPT."""
    if config.ga_send.dpt is None:
        # without DPT only raw payloads are allowed
        if isinstance(config.data, RawPayload):
            return config
        raise probatio.Invalid(
            "A value requires a data point type, without one only raw payloads"
            " can be sent",
            translation_key="value_requires_dpt",
        )

    transcoder = DPTBase.parse_transcoder(config.ga_send.dpt)
    assert transcoder is not None  # already checked by GASelector
    match config.data:
        case PayloadValue(value=value):
            try:
                transcoder.to_knx(value)
            except ConversionError as ex:
                raise probatio.Invalid(
                    f"Value invalid for DPT {transcoder.dpt_number_str()}",
                    path=[CONF_DATA],
                    translation_key="value_invalid_for_dpt",
                    placeholders={"dpt": transcoder.dpt_number_str()},
                ) from ex
        case RawPayload(payload_length=length):
            if length != transcoder.payload_length or (
                length != 0 and transcoder.payload_type is DPTBinary
            ):
                raise probatio.Invalid(
                    f"Payload length invalid for DPT {transcoder.dpt_number_str()}",
                    path=[CONF_DATA],
                    translation_key="payload_length_invalid_for_dpt",
                    placeholders={"dpt": transcoder.dpt_number_str()},
                )
    return config


BUTTON_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(ButtonKnxConfig), _button_payload_matches_dpt
)


_TRAVELLING_TIME_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(min=0, max=1000, step=0.1, unit_of_measurement="s")
)


@dataclass(kw_only=True, slots=True)
class CoverKnxConfig:
    """UI configuration of a KNX cover."""

    ga_up_down: Annotated[
        GroupAddressConfig | None,
        ga(state=False, valid_dpt="1", dpa_write=[dpa.FB800.MOVE_UP_DOWN]),
    ] = None
    invert_updown: Annotated[bool, selector.BooleanSelector()] = False
    ga_stop: Annotated[
        GroupAddressConfig | None,
        ga(state=False, valid_dpt="1", dpa_write=[dpa.FB800.DEDICATED_STOP]),
    ] = None
    ga_step: Annotated[
        GroupAddressConfig | None,
        ga(state=False, valid_dpt="1", dpa_write=[dpa.FB800.STOP_STEP_UP_DOWN]),
    ] = None
    section_position_control: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_position_set: Annotated[
        GroupAddressConfig | None,
        ga(
            state=False,
            valid_dpt="5.001",
            dpa_write=[dpa.FB800.SET_ABS_POS_BLINDS_PERCENT],
        ),
    ] = None
    ga_position_state: Annotated[
        GroupAddressConfig | None,
        ga(
            write=False,
            valid_dpt="5.001",
            dpa_state=[dpa.FB800.CURRENT_ABS_POS_BLINDS_PERCENT],
        ),
    ] = None
    invert_position: Annotated[bool, selector.BooleanSelector()] = False
    section_tilt_control: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_angle: Annotated[
        GroupAddressConfig | None,
        ga(
            valid_dpt="5.001",
            dpa_write=[dpa.FB800.SET_ABS_POS_SLATS_PERCENT],
            dpa_state=[dpa.FB800.CURRENT_ABS_POS_SLATS_PERCENT],
        ),
    ] = None
    invert_angle: Annotated[bool, selector.BooleanSelector()] = False
    open_tilt_position: Annotated[
        int,
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=100, step=1, unit_of_measurement="%"
            )
        ),
        probatio.Coerce(int),
    ] = 100
    section_travel_time: Annotated[None, Key(remove=True), KNXSectionFlat()] = None
    travelling_time_up: Annotated[
        float, Key(required=True), _TRAVELLING_TIME_SELECTOR
    ] = 25
    travelling_time_down: Annotated[
        float, Key(required=True), _TRAVELLING_TIME_SELECTOR
    ] = 25
    sync_state: SyncState = True


def _cover_control_sub_validator(config: CoverKnxConfig) -> CoverKnxConfig:
    """Require a way to move the cover."""
    if not any(
        ga_config is not None and ga_config.write is not None
        for ga_config in (config.ga_up_down, config.ga_position_set)
    ):
        raise probatio.Invalid(
            "At least one of 'Open/Close control' or"
            " 'Position - Set position' is required.",
            translation_key="cover_control_required",
        )
    return config


COVER_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(CoverKnxConfig, extra=probatio.REMOVE_EXTRA),
    _cover_control_sub_validator,
)


@dataclass(kw_only=True, slots=True)
class DateKnxConfig:
    """UI configuration of a KNX date entity."""

    ga_date: Annotated[GroupAddressConfig, ga(write_required=True, valid_dpt="11.001")]
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: SyncState = True


DATE_KNX_SCHEMA = probatio.DataclassSchema(DateKnxConfig)


@dataclass(kw_only=True, slots=True)
class DatetimeKnxConfig:
    """UI configuration of a KNX datetime entity."""

    ga_datetime: Annotated[
        GroupAddressConfig, ga(write_required=True, valid_dpt="19.001")
    ]
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: SyncState = True


DATETIME_KNX_SCHEMA = probatio.DataclassSchema(DatetimeKnxConfig)


@dataclass(kw_only=True, slots=True)
class FanSpeedPercentage:
    """Fan speed controlled in percent."""

    ga_speed: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            valid_dpt="5.001",
            dpa_write=[dpa.FB372.ACT_TARGET_FAN_SPEED],
            dpa_state=[dpa.FB372.ACT_CURR_FAN_SPEED],
        ),
    ]


@dataclass(kw_only=True, slots=True)
class FanSpeedStep:
    """Fan speed controlled in steps."""

    ga_step: Annotated[GroupAddressConfig, ga(write_required=True, valid_dpt="5.010")]
    max_step: Annotated[
        int,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=100, step=1, mode=selector.NumberSelectorMode.BOX
            )
        ),
        probatio.Coerce(int),
    ] = 3


@dataclass(kw_only=True, slots=True)
class FanKnxConfig:
    """UI configuration of a KNX fan."""

    ga_switch: Annotated[
        GroupAddressConfig | None, ga(write_required=True, valid_dpt="1")
    ] = None
    speed: Annotated[
        FanSpeedPercentage | FanSpeedStep | None,
        group_select(
            ("percentage_mode", FanSpeedPercentage),
            ("step_mode", FanSpeedStep),
            collapsible=False,
        ),
    ] = None
    ga_oscillation: Annotated[
        GroupAddressConfig | None, ga(write_required=True, valid_dpt="1")
    ] = None
    sync_state: SyncState = True


def _fan_switch_or_speed_required(config: FanKnxConfig) -> FanKnxConfig:
    """Require a switch or a speed address."""
    if config.ga_switch is None and config.speed is None:
        raise probatio.AnyInvalid(
            "At least one of 'Switch' or 'Fan speed' is required.",
            translation_key="fan_switch_or_speed_required",
        )
    return config


FAN_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(FanKnxConfig), _fan_switch_or_speed_required
)


@unique
class LightColorMode(StrEnum):
    """Enum for light color mode."""

    RGB = "232.600"
    RGBW = "251.600"
    XYY = "242.600"


_hs_color_inclusion_msg = (
    "'Hue', 'Saturation' and 'Brightness' addresses are required for HSV configuration"
)


@dataclass(kw_only=True, slots=True)
class LightColorSingleAddress:
    """Light color controlled by a single group address."""

    ga_color: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=True,
            dpt=LightColorMode,
            dpa_write=[
                dpa.FB422.COLOUR_SET_XYY,
                dpa.FB423.COLOUR_SET_RGB,
                dpa.FB423.COLOUR_SET_RGBW,
            ],
            dpa_state=[
                dpa.FB422.CURRENT_COLOUR_XYY,
                dpa.FB423.CURRENT_COLOUR_RGB,
                dpa.FB423.CURRENT_COLOUR_RGBW,
            ],
        ),
    ] = None


@dataclass(kw_only=True, slots=True)
class LightColorIndividualAddresses:
    """Light color controlled by individual addresses per color channel."""

    ga_red_switch: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=False, valid_dpt="1", dpa_write=[dpa.FB423.SWITCH_ON_OFF_RED]
        ),
    ] = None
    ga_red_brightness: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            valid_dpt="5.001",
            dpa_write=[dpa.FB423.ABS_SETVALUE_CONTROL_RED],
            dpa_state=[dpa.FB423.ACTUAL_DIMMING_VALUE_RED],
        ),
    ]
    ga_green_switch: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=False,
            valid_dpt="1",
            dpa_write=[dpa.FB423.SWITCH_ON_OFF_GREEN],
        ),
    ] = None
    ga_green_brightness: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            valid_dpt="5.001",
            dpa_write=[dpa.FB423.ABS_SETVALUE_CONTROL_GREEN],
            dpa_state=[dpa.FB423.ACTUAL_DIMMING_VALUE_GREEN],
        ),
    ]
    ga_blue_switch: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=False,
            valid_dpt="1",
            dpa_write=[dpa.FB423.SWITCH_ON_OFF_BLUE],
        ),
    ] = None
    ga_blue_brightness: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            valid_dpt="5.001",
            dpa_write=[dpa.FB423.ABS_SETVALUE_CONTROL_BLUE],
            dpa_state=[dpa.FB423.ACTUAL_DIMMING_VALUE_BLUE],
        ),
    ]
    ga_white_switch: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=False,
            valid_dpt="1",
            dpa_write=[dpa.FB423.SWITCH_ON_OFF_WHITE],
        ),
    ] = None
    ga_white_brightness: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=True,
            valid_dpt="5.001",
            dpa_write=[dpa.FB423.ABS_SETVALUE_CONTROL_WHITE],
            dpa_state=[dpa.FB423.ACTUAL_DIMMING_VALUE_WHITE],
        ),
    ] = None


@dataclass(kw_only=True, slots=True)
class LightColorHsvAddresses:
    """Light color controlled by hue and saturation addresses."""

    ga_hue: Annotated[GroupAddressConfig, ga(write_required=True, valid_dpt="5.003")]
    ga_saturation: Annotated[
        GroupAddressConfig, ga(write_required=True, valid_dpt="5.001")
    ]


type LightColor = (
    LightColorSingleAddress | LightColorIndividualAddresses | LightColorHsvAddresses
)


@dataclass(kw_only=True, slots=True)
class LightKnxConfig:
    """UI configuration of a KNX light."""

    ga_switch: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=True,
            valid_dpt="1",
            dpa_write=[
                dpa.FB417.SWITCH_ON_OFF,
                dpa.FB418.SWITCH_ON_OFF,
                dpa.FB422.SWITCH_ON_OFF,
                dpa.FB423.COMBINED_SWITCH_ON_OFF,
                dpa.FB427.SWITCH_ON_OFF,
            ],
            dpa_state=[
                dpa.FB417.INFO_ON_OFF,
                dpa.FB418.INFO_ON_OFF,
                dpa.FB422.INFO_ON_OFF,
                dpa.FB423.COMBINED_INFO_ON_OFF,
                dpa.FB427.INFO_ON_OFF,
            ],
        ),
    ] = None
    ga_brightness: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=True,
            valid_dpt="5.001",
            dpa_write=[
                dpa.FB418.ABS_SETVALUE_CONTROL,
                dpa.FB422.ABS_SETVALUE_CONTROL,
                dpa.FB427.ABS_SETVALUE_CONTROL,
            ],
            dpa_state=[
                dpa.FB418.ACTUAL_DIMMING_VALUE,
                dpa.FB422.ACTUAL_DIMMING_VALUE,
                dpa.FB427.ACTUAL_DIMMING_VALUE,
            ],
        ),
    ] = None
    section_color_temp: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_color_temp: Annotated[
        GroupAddressConfig | None,
        ga(
            write_required=True,
            dpt=ColorTempModes,
            dpa_write=[dpa.FB427.ABS_COLOUR_TEMPERATURE_CONTROL],
            dpa_state=[dpa.FB427.CURRENT_COLOUR_TEMPERATURE],
        ),
    ] = None
    color_temp_min: Annotated[
        int,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=10000, step=1, unit_of_measurement="K"
            )
        ),
        probatio.Coerce(int),
    ] = 2700
    color_temp_max: Annotated[
        int,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=10000, step=1, unit_of_measurement="K"
            )
        ),
        probatio.Coerce(int),
    ] = 6000
    color: Annotated[
        LightColor | None,
        group_select(
            ("single_address", LightColorSingleAddress),
            ("individual_addresses", LightColorIndividualAddresses),
            ("hsv_addresses", LightColorHsvAddresses),
        ),
    ] = None
    sync_state: SyncState = True


def _light_control_required(config: LightKnxConfig) -> LightKnxConfig:
    """Require a switch or individual color addresses, and brightness for HSV."""
    if config.ga_switch is None and not isinstance(
        config.color, LightColorIndividualAddresses
    ):
        raise probatio.AnyInvalid(
            "At least one of 'Switch' or 'Individual addresses' is required.",
            translation_key="light_switch_or_individual_colors_required",
        )
    if (
        isinstance(config.color, LightColorHsvAddresses)
        and config.ga_brightness is None
    ):
        raise probatio.AnyInvalid(
            _hs_color_inclusion_msg, translation_key="light_hsv_requires_brightness"
        )
    return config


LIGHT_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(LightKnxConfig), _light_control_required
)


@dataclass(kw_only=True, slots=True)
class NotifyKnxConfig:
    """UI configuration of a KNX notify entity."""

    ga_send: Annotated[
        GroupAddressConfig,
        ga(state=False, passive=False, write_required=True, dpt=["string"]),
    ]


NOTIFY_KNX_SCHEMA = probatio.DataclassSchema(NotifyKnxConfig)


@dataclass(kw_only=True, slots=True)
class NumberKnxConfig:
    """UI configuration of a KNX number entity."""

    ga_sensor: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            dpt=["numeric"],
            dpa_write=[dpa.FB1019.ANALOG_OUT_SETP],
            dpa_state=[dpa.FB1019.STATUS_ANALOG_OUTPUT],
        ),
    ]
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    section_advanced_options: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    mode: Annotated[
        str,
        Key(required=True),
        selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(NumberMode),
                translation_key="component.knx.config_panel.entities.create.number.knx.mode",
            ),
        ),
    ] = NumberMode.AUTO
    min: Annotated[float | None, probatio.Maybe(selector.NumberSelector())] = None
    max: Annotated[float | None, probatio.Maybe(selector.NumberSelector())] = None
    step: Annotated[
        float | None,
        probatio.Maybe(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, step="any", mode=selector.NumberSelectorMode.BOX
                )
            )
        ),
    ] = None
    device_class: Annotated[
        str | None,
        probatio.Maybe(
            selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(domain=Platform.NUMBER)
            )
        ),
    ] = None
    unit_of_measurement: Annotated[
        str | None,
        probatio.Maybe(
            selector.UnitOfMeasurementSelector(
                selector.UnitOfMeasurementSelectorConfig(
                    context={"filter_device_class": "device_class"}
                ),
            )
        ),
    ] = None
    sync_state: SyncState = True


def _number_limit_sub_validator(config: NumberKnxConfig) -> NumberKnxConfig:
    """Validate min, max, and step values for a number entity."""
    assert config.ga_sensor.dpt is not None  # required by the selector
    transcoder = DPTNumeric.parse_transcoder(config.ga_sensor.dpt)
    assert transcoder is not None  # already checked by GASelector
    validate_number_attributes(
        transcoder,
        min_config=config.min,
        max_config=config.max,
        step_config=config.step,
        device_class=config.device_class,
        unit_of_measurement=config.unit_of_measurement,
    )
    return config


NUMBER_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(NumberKnxConfig),
    _number_limit_sub_validator,
)


@dataclass(kw_only=True, slots=True)
class SceneKnxConfig:
    """UI configuration of a KNX scene."""

    ga_scene: Annotated[
        GroupAddressConfig,
        ga(
            state=False,
            passive=False,
            write_required=True,
            valid_dpt=["17.001", "18.001"],
        ),
    ]
    scene_number: Annotated[
        int,
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=64, step=1, mode=selector.NumberSelectorMode.BOX
            )
        ),
        probatio.Coerce(int),
    ]


SCENE_KNX_SCHEMA = probatio.DataclassSchema(SceneKnxConfig)


@dataclass(kw_only=True, slots=True)
class SelectOptionsFromDpt:
    """Select options derived from an enum DPT."""

    ga_enum: Annotated[GroupAddressConfig, ga(write_required=True, dpt=["enum"])]


@dataclass(kw_only=True, slots=True)
class SelectCustomOptions:
    """Manually configured select options."""

    ga_custom: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            dpt=["numeric", "enum", "complex", "string"],
            dpt_required=False,
        ),
    ]
    custom_options: Annotated[
        list[SelectOption],
        probatio.Coerce(KnxSelectOptionsSelector(ga_path=SelectConf.GA_CUSTOM)),
    ]


@dataclass(kw_only=True, slots=True)
class SelectKnxConfig:
    """UI configuration of a KNX select."""

    options_source: Annotated[
        SelectOptionsFromDpt | SelectCustomOptions,
        group_select(
            ("from_dpt", SelectOptionsFromDpt),
            ("custom", SelectCustomOptions),
            collapsible=False,
        ),
    ]
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: SyncState = True


def _select_options_match_dpt(config: SelectKnxConfig) -> SelectKnxConfig:
    """Validate select options against the configured DPT."""
    match config.options_source:
        case SelectOptionsFromDpt(ga_enum=ga_enum):
            if (
                ga_enum.dpt is None
                or get_supported_dpts()[ga_enum.dpt]["dpt_class"] != "enum"
            ):
                raise probatio.Invalid(
                    "An enum data point type is required",
                    path=[SelectConf.OPTIONS_SOURCE, SelectConf.GA_ENUM],
                    translation_key="enum_dpt_required",
                )
        case SelectCustomOptions(ga_custom=ga_custom, custom_options=options):
            _validate_custom_options(options, ga_custom.dpt)
    return config


def _validate_custom_options(options: list[SelectOption], dpt: str | None) -> None:
    """Validate manually configured options.

    Options are typed values (needing a DPT) or raw payloads. Payload ranges are
    validated per option by the options selector. All options are sent to the
    same group address, so they have to share a single payload length - taken
    from the DPT if one is configured.
    """
    error_path: list[Hashable] = [SelectConf.OPTIONS_SOURCE, SelectConf.CUSTOM_OPTIONS]
    if not options:
        raise probatio.Invalid(
            "At least one option is required",
            path=error_path,
            translation_key="select_option_required",
        )

    transcoder = DPTBase.parse_transcoder(dpt) if dpt is not None else None
    payload_length = raw_payload_length(transcoder) if transcoder is not None else None

    options_seen: set[str] = set()
    payloads_seen: set[int] = set()
    for option in options:
        name = option.name
        if name in options_seen:
            raise probatio.Invalid(
                f"Duplicate option not allowed: {name}",
                path=error_path,
                translation_key="select_option_duplicate",
                placeholders={"option": name},
            )
        options_seen.add(name)

        match option.data:
            case PayloadValue(value=value):
                if transcoder is None:
                    raise probatio.Invalid(
                        f"A data point type is required for typed option '{name}'",
                        path=error_path,
                        translation_key="select_option_value_requires_dpt",
                        placeholders={"option": name},
                    )
                try:
                    payload = int.from_bytes(
                        transcoder.validate_payload(transcoder.to_knx(value)),
                        byteorder="big",
                    )
                except ConversionError as ex:
                    raise probatio.Invalid(
                        f"Value invalid for option '{name}' with DPT "
                        f"{transcoder.dpt_number_str()}",
                        path=error_path,
                        translation_key="select_option_value_invalid_for_dpt",
                        placeholders={
                            "option": name,
                            "dpt": transcoder.dpt_number_str(),
                        },
                    ) from ex
            case RawPayload(payload=payload, payload_length=option_length):
                if payload_length is None:
                    payload_length = option_length
                elif option_length != payload_length:
                    placeholders: dict[str, Any] = {
                        "option": name,
                        "payload_length": option_length,
                        "expected_length": payload_length,
                    }
                    if transcoder is None:
                        raise probatio.Invalid(
                            f"Payload length {option_length} of option '{name}'"
                            f" doesn't match payload length {payload_length} of"
                            " the other options",
                            path=error_path,
                            translation_key="select_option_payload_length_mismatch",
                            placeholders=placeholders,
                        )
                    raise probatio.Invalid(
                        f"Payload length {option_length} of option '{name}' doesn't"
                        f" match payload length {payload_length} of DPT"
                        f" {transcoder.dpt_number_str()}",
                        path=error_path,
                        translation_key="select_option_payload_length_mismatch_dpt",
                        placeholders={
                            **placeholders,
                            "dpt": transcoder.dpt_number_str(),
                        },
                    )

        if payload in payloads_seen:
            raise probatio.Invalid(
                f"Duplicate payload not allowed for option '{name}'",
                path=error_path,
                translation_key="select_option_payload_duplicate",
                placeholders={"option": name},
            )
        payloads_seen.add(payload)


SELECT_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(SelectKnxConfig), _select_options_match_dpt
)


@dataclass(kw_only=True, slots=True)
class SwitchKnxConfig:
    """UI configuration of a KNX switch."""

    ga_switch: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            valid_dpt="1",
            dpa_write=[dpa.FB417.SWITCH_ON_OFF, dpa.FB1018.DIGITAL_OUT_SETP],
            dpa_state=[dpa.FB417.INFO_ON_OFF, dpa.FB1018.STATUS_DIGITAL_OUTPUT],
        ),
    ]
    invert: Annotated[bool, selector.BooleanSelector()] = False
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: SyncState = True


SWITCH_KNX_SCHEMA = probatio.DataclassSchema(SwitchKnxConfig)


@dataclass(kw_only=True, slots=True)
class TextKnxConfig:
    """UI configuration of a KNX text entity."""

    ga_text: Annotated[GroupAddressConfig, ga(write_required=True, dpt=["string"])]
    mode: Annotated[
        str,
        Key(required=True),
        selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(TextMode),
                translation_key="component.knx.config_panel.entities.create.text.knx.mode",
            ),
        ),
    ] = TextMode.TEXT
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: SyncState = True


TEXT_KNX_SCHEMA = probatio.DataclassSchema(TextKnxConfig)


@dataclass(kw_only=True, slots=True)
class TimeKnxConfig:
    """UI configuration of a KNX time entity."""

    ga_time: Annotated[GroupAddressConfig, ga(write_required=True, valid_dpt="10.001")]
    respond_to_read: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: SyncState = True


TIME_KNX_SCHEMA = probatio.DataclassSchema(TimeKnxConfig)


@dataclass(kw_only=True, slots=True)
class ValveKnxConfig:
    """UI configuration of a KNX valve."""

    ga_open_close: Annotated[
        GroupAddressConfig | None,
        ga(state=False, valid_dpt="1", dpa_write=[dpa.FB800.MOVE_UP_DOWN]),
    ] = None
    invert_open_close: Annotated[bool, selector.BooleanSelector()] = False
    ga_stop: Annotated[
        GroupAddressConfig | None,
        ga(state=False, valid_dpt="1", dpa_write=[dpa.FB800.DEDICATED_STOP]),
    ] = None
    ga_step: Annotated[
        GroupAddressConfig | None,
        ga(state=False, valid_dpt="1", dpa_write=[dpa.FB800.STOP_STEP_UP_DOWN]),
    ] = None
    section_position_control: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_position_set: Annotated[
        GroupAddressConfig | None,
        ga(
            state=False,
            valid_dpt=["5.001", "1"],
            dpa_write=[dpa.FB800.SET_ABS_POS_BLINDS_PERCENT],
        ),
    ] = None
    ga_position_state: Annotated[
        GroupAddressConfig | None,
        ga(
            write=False,
            valid_dpt=["5.001", "1"],
            dpa_state=[dpa.FB800.CURRENT_ABS_POS_BLINDS_PERCENT],
        ),
    ] = None
    invert_position: Annotated[bool, selector.BooleanSelector()] = False
    section_travel_time: Annotated[None, Key(remove=True), KNXSectionFlat()] = None
    travelling_time_open: Annotated[
        float, Key(required=True), _TRAVELLING_TIME_SELECTOR
    ] = 25
    travelling_time_close: Annotated[
        float, Key(required=True), _TRAVELLING_TIME_SELECTOR
    ] = 25
    sync_state: SyncState = True


VALVE_KNX_SCHEMA = probatio.DataclassSchema(ValveKnxConfig)


@unique
class ConfSetpointShiftMode(StrEnum):
    """Enum for setpoint shift mode."""

    COUNT = "6.010"
    FLOAT = "9.002"


@unique
class ConfClimateFanSpeedMode(StrEnum):
    """Enum for climate fan speed mode."""

    PERCENTAGE = "5.001"
    STEPS = "5.010"


_TEMPERATURE_STEP_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(min=0.1, max=2, step=0.1, unit_of_measurement="K")
)


@dataclass(kw_only=True, slots=True)
class ClimateTargetTemperature:
    """Target temperature set directly."""

    ga_temperature_target: Annotated[
        GroupAddressConfig,
        ga(
            write_required=True,
            valid_dpt="9.001",
            dpa_write=[dpa.FB398.TEMP_ROOM_SETP_USER_ABS],
            dpa_state=[
                dpa.FB399.TEMP_ROOM_SETP_ACT,
                dpa.FB398.TEMP_ROOM_SETP_USER_ABS_EFF,
            ],
        ),
    ]
    min_temp: Annotated[
        float,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=-20, max=80, step=1, unit_of_measurement="°C"
            )
        ),
    ] = 7
    max_temp: Annotated[
        float,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=100, step=1, unit_of_measurement="°C"
            )
        ),
    ] = 28
    temperature_step: Annotated[
        float, Key(required=True), _TEMPERATURE_STEP_SELECTOR
    ] = 0.1


@dataclass(kw_only=True, slots=True)
class ClimateSetpointShift:
    """Target temperature set by shifting a base setpoint."""

    ga_temperature_target: Annotated[
        GroupAddressConfig, ga(write=False, state_required=True, valid_dpt="9.001")
    ]
    ga_setpoint_shift: Annotated[
        GroupAddressConfig,
        ga(write_required=True, state_required=True, dpt=ConfSetpointShiftMode),
    ]
    setpoint_shift_min: Annotated[
        float,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=-32, max=0, step=1, unit_of_measurement="K"
            )
        ),
    ] = -6
    setpoint_shift_max: Annotated[
        float,
        Key(required=True),
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=32, step=1, unit_of_measurement="K"
            )
        ),
    ] = 6
    temperature_step: Annotated[
        float, Key(required=True), _TEMPERATURE_STEP_SELECTOR
    ] = 0.1


@dataclass(kw_only=True, slots=True)
class ClimateKnxConfig:
    """UI configuration of a KNX climate entity."""

    ga_temperature_current: Annotated[
        GroupAddressConfig,
        ga(
            write=False,
            state_required=True,
            valid_dpt="9.001",
            # the room temperature input of a controller carries the same value
            dpa_state=[dpa.FB321.TEMP_ROOM, dpa.FB399.TEMP_ROOM],
        ),
    ]
    ga_humidity_current: Annotated[
        GroupAddressConfig | None,
        ga(write=False, valid_dpt="9.007", dpa_state=[dpa.FB337.HUM_REL_ROOM]),
    ] = None
    target_temperature: Annotated[
        ClimateTargetTemperature | ClimateSetpointShift,
        group_select(
            ("group_direct_temp", ClimateTargetTemperature),
            ("group_setpoint_shift", ClimateSetpointShift),
            collapsible=False,
        ),
    ]
    section_activity: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_active: Annotated[GroupAddressConfig | None, ga(write=False, valid_dpt="1")] = (
        None
    )
    ga_valve: Annotated[
        GroupAddressConfig | None,
        ga(
            write=False,
            valid_dpt="5.001",
            dpa_state=[
                dpa.FB399.ACT_TARGET_POS_HEAT_STAGE_A,
                dpa.FB399.ACT_TARGET_POS_COOL_STAGE_A,
            ],
        ),
    ] = None
    section_operation_mode: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_operation_mode: Annotated[
        GroupAddressConfig | None,
        ga(
            valid_dpt="20.102",
            dpa_write=[dpa.FB398.HVAC_MODE_USER],
            dpa_state=[dpa.FB399.HVAC_MODE_ACT, dpa.FB398.HVAC_MODE_EFF],
        ),
    ] = None
    ignore_auto_mode: Annotated[bool, selector.BooleanSelector()] = False
    section_operation_mode_individual: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_operation_mode_comfort: Annotated[
        GroupAddressConfig | None, ga(state=False, valid_dpt="1")
    ] = None
    ga_operation_mode_economy: Annotated[
        GroupAddressConfig | None, ga(state=False, valid_dpt="1")
    ] = None
    ga_operation_mode_standby: Annotated[
        GroupAddressConfig | None, ga(state=False, valid_dpt="1")
    ] = None
    ga_operation_mode_protection: Annotated[
        GroupAddressConfig | None, ga(state=False, valid_dpt="1")
    ] = None
    section_heat_cool: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_heat_cool: Annotated[
        GroupAddressConfig | None,
        ga(
            valid_dpt="1.100",
            dpa_write=[dpa.FB399.CHANGE_OVER_STATUS],
            dpa_state=[dpa.FB399.HEAT_COOL_MODE_ACT],
        ),
    ] = None
    section_on_off: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_on_off: Annotated[GroupAddressConfig | None, ga(valid_dpt="1")] = None
    on_off_invert: Annotated[bool, selector.BooleanSelector()] = False
    section_controller_mode: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_controller_mode: Annotated[
        GroupAddressConfig | None,
        ga(
            valid_dpt="20.105",
            dpa_write=[dpa.FB399.CONTR_MODE],
            dpa_state=[dpa.FB399.CONTR_MODE_ACT],
        ),
    ] = None
    ga_controller_status: Annotated[GroupAddressConfig | None, ga(write=False)] = None
    default_controller_mode: Annotated[
        str,
        Key(required=True),
        selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(HVACMode),
                translation_key="component.climate.selector.hvac_mode",
            )
        ),
    ] = HVACMode.HEAT
    section_fan: Annotated[None, Key(remove=True), KNXSectionFlat(collapsible=True)] = (
        None
    )
    ga_fan_speed: Annotated[
        GroupAddressConfig | None,
        ga(
            dpt=ConfClimateFanSpeedMode,
            dpa_write=[dpa.FB399.FAN_SPEED_USER, dpa.FB399.FAN_STEP_USER],
            dpa_state=[dpa.FB399.ACT_TARGET_FAN_SPEED],
        ),
    ] = None
    fan_max_step: Annotated[
        int,
        Key(required=True),
        selector.NumberSelector(selector.NumberSelectorConfig(min=1, max=100, step=1)),
        probatio.Coerce(int),
    ] = 3
    fan_zero_mode: Annotated[
        str,
        Key(required=True),
        selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(FanZeroMode),
                translation_key="component.knx.config_panel.entities.create.climate.knx.fan_zero_mode",
            )
        ),
    ] = FanZeroMode.OFF
    ga_fan_swing: Annotated[GroupAddressConfig | None, ga(valid_dpt="1")] = None
    ga_fan_swing_horizontal: Annotated[GroupAddressConfig | None, ga(valid_dpt="1")] = (
        None
    )
    sync_state: SyncState = True


CLIMATE_KNX_SCHEMA = probatio.DataclassSchema(ClimateKnxConfig)


@dataclass(kw_only=True, slots=True)
class SensorKnxConfig:
    """UI configuration of a KNX sensor."""

    ga_sensor: Annotated[
        GroupAddressConfig,
        ga(
            write=False,
            state_required=True,
            dpt=["numeric", "string"],
            valid_dpt=[
                "11.001",  # date
                "19.001",  # datetime
                *get_sensor_enum_dpts(),
            ],
            dpa_state=[
                dpa.FB180.TEMP_DHW,
                dpa.FB187.TEMP_COLLECTOR,
                dpa.FB320.TEMP_OUTSIDE,
                dpa.FB321.TEMP_ROOM,
                dpa.FB322.TEMP_SUPPLY_AIR,
                dpa.FB323.TEMP_RETURN_AIR,
                dpa.FB324.TEMP_FLOW_WATER,
                dpa.FB325.TEMP_RETURN_WATER,
                dpa.FB326.TEMP_FLOW_WATER_COND,
                dpa.FB327.TEMP_RETURN_WATER_COND,
                dpa.FB328.TEMP_DISCHARGE_AIR,
                dpa.FB329.TEMP_FLOOR,
                dpa.FB330.AQ_OUTSIDE,
                dpa.FB331.AQ_ROOM,
                dpa.FB332.AQ_SUPPLY_AIR,
                dpa.FB333.AQ_RETURN_AIR,
                dpa.FB336.HUM_REL_OUTSIDE,
                dpa.FB337.HUM_REL_ROOM,
                dpa.FB338.HUM_REL_SUPPLY_AIR,
                dpa.FB339.HUM_REL_RETURN_AIR,
                dpa.FB348.SUN_INTENSITY,
                dpa.FB409.ROOM_ILLUMINATION,
                dpa.FB410.INDOOR_LUMINANCE,
                dpa.FB1013.ATMOSPHERIC_PRESSURE_ABS,
                dpa.FB1015.ANALOG_INPUT_VALUE,
                dpa.FB1016.TEMP_VALUE,
                # meters: the consumption is the main value of the channel
                dpa.FB1101.CURRENT_ENERGY_CONSUMPTION,
                dpa.FB1102.CURRENT_ENERGY_CONSUMPTION,
                dpa.FB1103.CURRENT_VOLUME_CONSUMPTION,
                dpa.FB1104.CURRENT_ENERGY_CONSUMPTION,
                dpa.FB1105.CURRENT_VOLUME_CONSUMPTION,
                dpa.FB1110.CURRENT_ENERGY_CONSUMPTION,
            ],
        ),
    ]
    section_advanced_options: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    device_class: Annotated[
        str | None,
        probatio.Maybe(
            selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(domain=Platform.SENSOR)
            )
        ),
    ] = None
    state_class: Annotated[
        str | None, probatio.Maybe(selector.StateClassSelector())
    ] = None
    unit_of_measurement: Annotated[
        str | None,
        probatio.Maybe(
            selector.UnitOfMeasurementSelector(
                selector.UnitOfMeasurementSelectorConfig(
                    context={
                        "filter_device_class": "device_class",
                        "filter_state_class": "state_class",
                    }
                ),
            )
        ),
    ] = None
    always_callback: Annotated[bool, selector.BooleanSelector()] = False
    sync_state: Annotated[SyncStateAllowFalse, Key(required=True)] = True


def _sensor_attribute_sub_validator(config: SensorKnxConfig) -> SensorKnxConfig:
    """Validate state_class, device_class and unit compatibility."""
    assert config.ga_sensor.dpt is not None  # required by the selector
    dpt_info = get_supported_dpts()[config.ga_sensor.dpt]
    if (
        config.device_class == SensorDeviceClass.ENUM
        and dpt_info["sensor_device_class"] is not SensorDeviceClass.ENUM
    ):
        # options of an enum sensor are only provided by enum DPTs
        raise probatio.Invalid(
            "Device class 'enum' is only supported for enum DPTs",
            path=[CONF_DEVICE_CLASS],
            translation_key="sensor_enum_device_class_unsupported",
        )
    validate_sensor_attributes(
        dpt_info,
        state_class=config.state_class,
        device_class=config.device_class,
        unit_of_measurement=config.unit_of_measurement,
    )
    return config


SENSOR_KNX_SCHEMA = AllSerializeFirst(
    probatio.DataclassSchema(SensorKnxConfig),
    _sensor_attribute_sub_validator,
)


@dataclass(kw_only=True, slots=True)
class WeatherKnxConfig:
    """UI configuration of a KNX weather entity."""

    ga_temperature: Annotated[
        GroupAddressConfig, ga(write=False, state_required=True, valid_dpt="9.001")
    ]
    ga_humidity: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.007")
    ] = None
    ga_air_pressure: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt=["9.006", "14.058"])
    ] = None
    ga_wind_speed: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.005")
    ] = None
    ga_wind_bearing: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="5.003")
    ] = None
    section_brightness: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_brightness_east: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.004")
    ] = None
    ga_brightness_south: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.004")
    ] = None
    ga_brightness_west: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.004")
    ] = None
    ga_brightness_north: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.004")
    ] = None
    section_day_night: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_day_night: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="1.024")
    ] = None
    invert_day_night: Annotated[bool, selector.BooleanSelector()] = False
    section_alarms: Annotated[
        None, Key(remove=True), KNXSectionFlat(collapsible=True)
    ] = None
    ga_rain_alarm: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="1")
    ] = None
    ga_frost_alarm: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="1")
    ] = None
    ga_wind_alarm: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="1")
    ] = None
    sync_state: SyncState = True


WEATHER_KNX_SCHEMA = probatio.DataclassSchema(WeatherKnxConfig)

KNX_SCHEMA_FOR_PLATFORM: dict[Platform, probatio.Schema | AllSerializeFirst] = {
    Platform.BINARY_SENSOR: BINARY_SENSOR_KNX_SCHEMA,
    Platform.BUTTON: BUTTON_KNX_SCHEMA,
    Platform.CLIMATE: CLIMATE_KNX_SCHEMA,
    Platform.COVER: COVER_KNX_SCHEMA,
    Platform.DATE: DATE_KNX_SCHEMA,
    Platform.DATETIME: DATETIME_KNX_SCHEMA,
    Platform.FAN: FAN_KNX_SCHEMA,
    Platform.LIGHT: LIGHT_KNX_SCHEMA,
    Platform.NOTIFY: NOTIFY_KNX_SCHEMA,
    Platform.NUMBER: NUMBER_KNX_SCHEMA,
    Platform.SCENE: SCENE_KNX_SCHEMA,
    Platform.SELECT: SELECT_KNX_SCHEMA,
    Platform.SENSOR: SENSOR_KNX_SCHEMA,
    Platform.SWITCH: SWITCH_KNX_SCHEMA,
    Platform.TEXT: TEXT_KNX_SCHEMA,
    Platform.TIME: TIME_KNX_SCHEMA,
    Platform.VALVE: VALVE_KNX_SCHEMA,
    Platform.WEATHER: WEATHER_KNX_SCHEMA,
}

ENTITY_STORE_DATA_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Required(CONF_PLATFORM): probatio.All(
                probatio.Coerce(Platform),
                probatio.In(SUPPORTED_PLATFORMS_UI),
            ),
            probatio.Required(CONF_DATA): dict,
        },
        extra=probatio.ALLOW_EXTRA,
    ),
    probatio.TaggedUnion(
        CONF_PLATFORM,
        {
            platform: probatio.Schema(
                {
                    probatio.Required(CONF_DATA): probatio.All(
                        probatio.Schema(
                            {
                                probatio.Required(CONF_ENTITY): base_entity_schema(
                                    platform
                                ),
                                probatio.Required(DOMAIN): knx_schema,
                            },
                            extra=probatio.PREVENT_EXTRA,  # restrict in data key for yaml edit
                        ),
                        _to_entity_data,
                    ),
                },
                extra=probatio.ALLOW_EXTRA,  # eg. "type" from WS-endpoint when validating directly
            )
            for platform, knx_schema in KNX_SCHEMA_FOR_PLATFORM.items()
        },
    ),
)

CREATE_ENTITY_BASE_SCHEMA: VolDictType = {
    probatio.Required(CONF_PLATFORM): str,
    probatio.Required(
        CONF_DATA
    ): dict,  # validated by ENTITY_STORE_DATA_SCHEMA for platform
}

UPDATE_ENTITY_BASE_SCHEMA = {
    probatio.Required(CONF_ENTITY_ID): str,
    **CREATE_ENTITY_BASE_SCHEMA,
}


class EntityRegistryOptions(TypedDict, total=False):
    """Applied once to the registry entry of a new entity, not kept in the store."""

    area: RegistryAreaOption
    # only for platforms in REGISTRY_DEVICE_CLASSES
    device_class: str


REGISTRY_DEVICE_CLASSES: dict[Platform, type[StrEnum]] = {
    Platform.BINARY_SENSOR: BinarySensorDeviceClass,
    Platform.COVER: CoverDeviceClass,
    Platform.SWITCH: SwitchDeviceClass,
}


def _registry_options_schema(platform: Platform) -> probatio.Schema:
    schema: VolDictType = {probatio.Optional(CONF_AREA): KNXAreaSelector()}
    if device_class := REGISTRY_DEVICE_CLASSES.get(platform):
        schema[probatio.Optional(CONF_DEVICE_CLASS)] = probatio.All(
            selector.DeviceClassSelector(
                selector.DeviceClassSelectorConfig(domain=platform)
            ),
            probatio.Coerce(device_class),
        )
    return probatio.Schema(schema)


REGISTRY_SCHEMA_FOR_PLATFORM: dict[Platform, probatio.Schema] = {
    platform: _registry_options_schema(platform) for platform in KNX_SCHEMA_FOR_PLATFORM
}
