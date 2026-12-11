"""The HomeKit options of an entity, as a form for the Apple Home page."""

from collections.abc import Callable, Mapping
from typing import Any

import probatio

from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_CONTROL_PANEL_DOMAIN,
)
from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.humidifier import DOMAIN as HUMIDIFIER_DOMAIN
from homeassistant.components.input_number import DOMAIN as INPUT_NUMBER_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerDeviceClass,
)
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.valve import DOMAIN as VALVE_DOMAIN
from homeassistant.const import (
    ATTR_CODE,
    CONF_NAME,
    CONF_TYPE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import State
from homeassistant.helpers import selector

from .accessories import get_accessory_type
from .const import (
    CAMERA_MODE_SECURE_VIDEO,
    CAMERA_MODES,
    CONF_AUDIO_CODEC,
    CONF_AUDIO_MAP,
    CONF_AUDIO_PACKET_SIZE,
    CONF_CAMERA_MODE,
    CONF_FEATURE,
    CONF_FEATURE_LIST,
    CONF_LINKED_BATTERY_CHARGING_SENSOR,
    CONF_LINKED_BATTERY_SENSOR,
    CONF_LINKED_DOORBELL_SENSOR,
    CONF_LINKED_FILTER_CHANGE_INDICATION,
    CONF_LINKED_FILTER_LIFE_LEVEL,
    CONF_LINKED_HUMIDITY_SENSOR,
    CONF_LINKED_MOTION_SENSOR,
    CONF_LINKED_OBSTRUCTION_SENSOR,
    CONF_LINKED_PM25_SENSOR,
    CONF_LINKED_TEMPERATURE_SENSOR,
    CONF_LINKED_VALVE_DURATION,
    CONF_LINKED_VALVE_END_TIME,
    CONF_LOW_BATTERY_THRESHOLD,
    CONF_MAX_FPS,
    CONF_MAX_HEIGHT,
    CONF_MAX_WIDTH,
    CONF_STREAM_ADDRESS,
    CONF_STREAM_COUNT,
    CONF_STREAM_SOURCE,
    CONF_SUPPORT_AUDIO,
    CONF_THRESHOLD_CO,
    CONF_THRESHOLD_CO2,
    CONF_VIDEO_CODEC,
    CONF_VIDEO_MAP,
    CONF_VIDEO_PACKET_SIZE,
    CONF_VIDEO_PROFILE_NAMES,
    DEFAULT_VIDEO_CODEC,
    MAX_STREAM_COUNT,
    THRESHOLD_CO,
    THRESHOLD_CO2,
    TYPE_TELEVISION,
    VALID_AUDIO_CODECS,
    VALID_CLIMATE_TYPES,
    VALID_FAN_TYPES,
    VALID_MEDIA_PLAYER_TYPES,
    VALID_SWITCH_TYPES,
    VALID_VALVE_TYPES,
    VALID_VIDEO_CODECS,
    VIDEO_CODEC_COPY,
)
from .util import get_media_player_features, validate_entity_config

GROUP_OPTIONS = "options"
# The smallest resolution the camera offers Apple Home
MIN_STREAM_WIDTH = 320
MIN_STREAM_HEIGHT = 180
# Options whose choice is kept even when it is the default, as leaving them
# out lets Home Assistant pick for the entity
KEPT_CHOICES = (CONF_TYPE, CONF_VIDEO_CODEC, CONF_CAMERA_MODE)
GROUP_LINKED = "linked"
GROUP_VIDEO_STREAM = "video_stream"
# The lowest and highest value of each number, in the form and in updates
NUMBER_RANGES: dict[str, tuple[int, int | None]] = {
    CONF_LOW_BATTERY_THRESHOLD: (0, 100),
    CONF_THRESHOLD_CO: (0, None),
    CONF_THRESHOLD_CO2: (0, None),
    CONF_MAX_WIDTH: (MIN_STREAM_WIDTH, None),
    CONF_MAX_HEIGHT: (MIN_STREAM_HEIGHT, None),
    CONF_MAX_FPS: (1, None),
    CONF_STREAM_COUNT: (1, MAX_STREAM_COUNT),
    CONF_VIDEO_PACKET_SIZE: (1, None),
    CONF_AUDIO_PACKET_SIZE: (1, None),
}


def _field(
    name: str, field_selector: selector.Selector, group: str = GROUP_OPTIONS
) -> dict[str, Any]:
    return {
        "name": name,
        "selector": field_selector.serialize()["selector"],
        "group": group,
    }


def _entity(
    name: str, domains: list[str], device_class: str | None = None
) -> dict[str, Any]:
    entity_filter = selector.EntityWithDeviceFilterSelectorConfig(domain=domains)
    if device_class:
        entity_filter["device_class"] = device_class
    return _field(
        name,
        selector.EntitySelector(selector.EntitySelectorConfig(filter=entity_filter)),
        GROUP_LINKED,
    )


def _select(
    name: str, options: list[str], group: str = GROUP_OPTIONS, multiple: bool = False
) -> dict[str, Any]:
    return _field(
        name,
        selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=options,
                multiple=multiple,
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key=name,
            )
        ),
        group,
    )


def _number(
    name: str, group: str = GROUP_OPTIONS, unit: str | None = None
) -> dict[str, Any]:
    minimum, maximum = NUMBER_RANGES[name]
    config = selector.NumberSelectorConfig(
        min=minimum, mode=selector.NumberSelectorMode.BOX
    )
    if maximum is not None:
        config["max"] = maximum
    if unit:
        config["unit_of_measurement"] = unit
    return _field(name, selector.NumberSelector(config), group)


def _text(
    name: str, group: str = GROUP_OPTIONS, password: bool = False
) -> dict[str, Any]:
    config = selector.TextSelectorConfig()
    if password:
        config["type"] = selector.TextSelectorType.PASSWORD
    return _field(name, selector.TextSelector(config), group)


def uses_feature_list(state: State) -> bool:
    """Return if the accessory of a media player has the controls it lists.

    TVs, projectors and receivers are accessories with controls of their own.
    """
    return state.attributes.get(EntityStateAttribute.DEVICE_CLASS) not in (
        MediaPlayerDeviceClass.TV,
        MediaPlayerDeviceClass.PROJECTOR,
        MediaPlayerDeviceClass.RECEIVER,
    )


def entity_option_fields(state: State, on_bridge: bool) -> list[dict[str, Any]]:
    """Return the fields of the options form for an entity.

    The choices are the ones validate_entity_config accepts. A camera on a
    bridge cannot record, so it has no camera mode.
    """
    domain = state.domain
    device_class = state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
    fields = [
        _text(CONF_NAME),
        _entity(CONF_LINKED_BATTERY_SENSOR, [SENSOR_DOMAIN], SensorDeviceClass.BATTERY),
        _entity(
            CONF_LINKED_BATTERY_CHARGING_SENSOR,
            [BINARY_SENSOR_DOMAIN],
            BinarySensorDeviceClass.BATTERY_CHARGING,
        ),
        _number(CONF_LOW_BATTERY_THRESHOLD, GROUP_LINKED, unit="%"),
    ]
    if domain in (ALARM_CONTROL_PANEL_DOMAIN, LOCK_DOMAIN):
        fields.append(_text(ATTR_CODE, password=True))
    if domain in (LOCK_DOMAIN, CAMERA_DOMAIN):
        fields.append(
            _entity(CONF_LINKED_DOORBELL_SENSOR, [BINARY_SENSOR_DOMAIN, EVENT_DOMAIN])
        )
    if domain == MEDIA_PLAYER_DOMAIN:
        if device_class in (
            MediaPlayerDeviceClass.TV,
            MediaPlayerDeviceClass.PROJECTOR,
        ):
            fields.append(_select(CONF_TYPE, VALID_MEDIA_PLAYER_TYPES))
        # The accessory refuses features the media player does not support
        elif uses_feature_list(state) and (
            features := get_media_player_features(state)
        ):
            fields.append(_select(CONF_FEATURE_LIST, features, multiple=True))
    elif domain == CAMERA_DOMAIN:
        if not on_bridge:
            fields.append(_select(CONF_CAMERA_MODE, CAMERA_MODES))
        fields.extend(
            [
                _entity(
                    CONF_LINKED_MOTION_SENSOR, [BINARY_SENSOR_DOMAIN, EVENT_DOMAIN]
                ),
                _field(
                    CONF_SUPPORT_AUDIO, selector.BooleanSelector(), GROUP_VIDEO_STREAM
                ),
                _select(CONF_VIDEO_CODEC, VALID_VIDEO_CODECS, GROUP_VIDEO_STREAM),
                _select(CONF_AUDIO_CODEC, VALID_AUDIO_CODECS, GROUP_VIDEO_STREAM),
                # Its URL can hold the credentials of the camera
                _text(CONF_STREAM_SOURCE, GROUP_VIDEO_STREAM, password=True),
                _text(CONF_STREAM_ADDRESS, GROUP_VIDEO_STREAM),
                _number(CONF_MAX_WIDTH, GROUP_VIDEO_STREAM, unit="px"),
                _number(CONF_MAX_HEIGHT, GROUP_VIDEO_STREAM, unit="px"),
                _number(CONF_MAX_FPS, GROUP_VIDEO_STREAM),
                _number(CONF_STREAM_COUNT, GROUP_VIDEO_STREAM),
                # Encoder names for the baseline, main and high profiles, in order
                _field(
                    CONF_VIDEO_PROFILE_NAMES,
                    selector.TextSelector(selector.TextSelectorConfig(multiple=True)),
                    GROUP_VIDEO_STREAM,
                ),
                _text(CONF_VIDEO_MAP, GROUP_VIDEO_STREAM),
                _text(CONF_AUDIO_MAP, GROUP_VIDEO_STREAM),
                _number(CONF_VIDEO_PACKET_SIZE, GROUP_VIDEO_STREAM),
                _number(CONF_AUDIO_PACKET_SIZE, GROUP_VIDEO_STREAM),
            ]
        )
    elif domain in (SWITCH_DOMAIN, VALVE_DOMAIN):
        fields.extend(
            [
                _select(
                    CONF_TYPE,
                    VALID_SWITCH_TYPES
                    if domain == SWITCH_DOMAIN
                    else VALID_VALVE_TYPES,
                ),
                _entity(
                    CONF_LINKED_VALVE_DURATION, [INPUT_NUMBER_DOMAIN, NUMBER_DOMAIN]
                ),
                _entity(CONF_LINKED_VALVE_END_TIME, [SENSOR_DOMAIN]),
            ]
        )
    elif domain == FAN_DOMAIN:
        fields.extend(
            [
                _select(CONF_TYPE, VALID_FAN_TYPES),
                _entity(
                    CONF_LINKED_HUMIDITY_SENSOR,
                    [SENSOR_DOMAIN],
                    SensorDeviceClass.HUMIDITY,
                ),
                _entity(
                    CONF_LINKED_PM25_SENSOR, [SENSOR_DOMAIN], SensorDeviceClass.PM25
                ),
                _entity(
                    CONF_LINKED_TEMPERATURE_SENSOR,
                    [SENSOR_DOMAIN],
                    SensorDeviceClass.TEMPERATURE,
                ),
                _entity(CONF_LINKED_FILTER_CHANGE_INDICATION, [BINARY_SENSOR_DOMAIN]),
                _entity(CONF_LINKED_FILTER_LIFE_LEVEL, [SENSOR_DOMAIN]),
            ]
        )
    elif domain == HUMIDIFIER_DOMAIN:
        fields.append(
            _entity(
                CONF_LINKED_HUMIDITY_SENSOR, [SENSOR_DOMAIN], SensorDeviceClass.HUMIDITY
            )
        )
    elif domain == COVER_DOMAIN:
        fields.append(_entity(CONF_LINKED_OBSTRUCTION_SENSOR, [BINARY_SENSOR_DOMAIN]))
    elif domain == CLIMATE_DOMAIN:
        fields.append(_select(CONF_TYPE, VALID_CLIMATE_TYPES))
    elif domain == SENSOR_DOMAIN:
        # Some are recognized by their entity ID
        a_type = get_accessory_type(state, {})
        if a_type == "CarbonMonoxideSensor":
            fields.append(_number(CONF_THRESHOLD_CO, unit="ppm"))
        elif a_type == "CarbonDioxideSensor":
            fields.append(_number(CONF_THRESHOLD_CO2, unit="ppm"))
    return fields


def entity_option_defaults(state: State) -> dict[str, Any]:
    """Return the values an entity uses when nothing is set."""
    defaults = to_form(validate_entity_config({state.entity_id: {}})[state.entity_id])
    # Without a type, the accessory picks one from the device class and the
    # linked sensors, so the schema's default type is not what it uses
    defaults.pop(CONF_TYPE, None)
    if state.domain == MEDIA_PLAYER_DOMAIN:
        if state.attributes.get(EntityStateAttribute.DEVICE_CLASS) in (
            MediaPlayerDeviceClass.TV,
            MediaPlayerDeviceClass.PROJECTOR,
        ):
            defaults[CONF_TYPE] = TYPE_TELEVISION
        elif uses_feature_list(state):
            # The accessory offers every control the player supports
            defaults[CONF_FEATURE_LIST] = get_media_player_features(state)
    elif state.domain == SENSOR_DOMAIN:
        # The accessories fall back to these
        a_type = get_accessory_type(state, {})
        if a_type == "CarbonMonoxideSensor":
            defaults[CONF_THRESHOLD_CO] = THRESHOLD_CO
        elif a_type == "CarbonDioxideSensor":
            defaults[CONF_THRESHOLD_CO2] = THRESHOLD_CO2
    return defaults


def to_form(config: Mapping[str, Any]) -> dict[str, Any]:
    """Return stored options in the shape the form edits them in."""
    values = dict(config)
    # YAML stores an empty list when it lists no controls, which is unset here
    if features := values.pop(CONF_FEATURE_LIST, None):
        values[CONF_FEATURE_LIST] = [
            item[CONF_FEATURE] if isinstance(item, dict) else item for item in features
        ]
    return values


def from_form(entity_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the form values, keeping only what differs from the defaults.

    Raises probatio.Invalid for invalid values.
    """
    # Without one, the accessory would fall back to every control
    if values.get(CONF_FEATURE_LIST) == []:
        raise probatio.Invalid("A media player needs at least one control")
    config = {
        key: value
        for key, value in values.items()
        if value is not None and value not in ("", [])
    }
    if CONF_FEATURE_LIST in config:
        config[CONF_FEATURE_LIST] = [
            {CONF_FEATURE: feature}
            for feature in probatio.Schema([str])(config[CONF_FEATURE_LIST])
        ]
    validated = validate_entity_config({entity_id: config})[entity_id]
    # Copying the stream needs no encoder profiles, so older short lists stay
    if (
        CONF_VIDEO_PROFILE_NAMES in config
        and validated.get(CONF_VIDEO_CODEC) != VIDEO_CODEC_COPY
        and (
            len(names := validated[CONF_VIDEO_PROFILE_NAMES]) != 3
            or not all(name.strip() for name in names)
        )
    ):
        raise probatio.Invalid("Video profiles need a name for each of the three")
    for key, (minimum, maximum) in NUMBER_RANGES.items():
        if key in validated and not (
            minimum <= validated[key] and (maximum is None or validated[key] <= maximum)
        ):
            raise probatio.Invalid(f"{key} is out of range")
    defaults = validate_entity_config({entity_id: {}})[entity_id]
    return {
        key: value
        for key, value in validated.items()
        if key not in defaults
        or defaults[key] != value
        or (key in KEPT_CHOICES and key in config)
    }


class OptionNotSupported(Exception):
    """An option the entity cannot use the way it is shared."""


class ControlsNotKnown(Exception):
    """The media player is not loaded, so its controls are not known."""


def validate_changes(
    state: State,
    saved: Mapping[str, Any],
    changes: dict[str, Any],
    *,
    on_bridge: bool,
    shared: bool,
    new_camera: bool,
    detect: Callable[[], Mapping[str, str]],
) -> dict[str, Any]:
    """Apply the changes to the saved options and return what to save.

    Raises OptionNotSupported, ControlsNotKnown or probatio.Invalid.
    """
    if changes.get(CONF_CAMERA_MODE) == CAMERA_MODE_SECURE_VIDEO and on_bridge:
        raise OptionNotSupported(
            "HomeKit Secure Video needs the camera paired on its own"
        )
    values = to_form(saved) | changes
    # The page can be stale, and the player can lose controls after they are saved
    if isinstance(features := values.get(CONF_FEATURE_LIST), list) and all(
        isinstance(feature, str) for feature in features
    ):
        if state.state == STATE_UNAVAILABLE:
            if CONF_FEATURE_LIST in changes:
                raise ControlsNotKnown(
                    "The media player is not loaded, so its controls are not known"
                )
        # TVs ignore the list, and YAML can give them controls they lack
        elif uses_feature_list(state) and (
            unsupported := set(features) - set(get_media_player_features(state))
        ):
            raise probatio.Invalid(
                f"The media player does not support {', '.join(sorted(unsupported))}"
            )
    # Secure Video records on motion, from a linked or a detected sensor
    if (
        values.get(CONF_CAMERA_MODE) == CAMERA_MODE_SECURE_VIDEO
        and (CONF_CAMERA_MODE in changes or CONF_LINKED_MOTION_SENSOR in changes)
        and not values.get(CONF_LINKED_MOTION_SENSOR)
        and CONF_LINKED_MOTION_SENSOR not in detect()
    ):
        raise probatio.Invalid("HomeKit Secure Video needs a motion sensor")
    # Same default as the options page shows for a camera not shared yet
    if new_camera:
        values = {CONF_VIDEO_CODEC: VIDEO_CODEC_COPY} | values
    config = from_form(state.entity_id, values)
    # An unshared camera without options starts with copy, so keep the default
    if not config and not shared and state.domain == CAMERA_DOMAIN:
        config[CONF_VIDEO_CODEC] = DEFAULT_VIDEO_CODEC
    return config
