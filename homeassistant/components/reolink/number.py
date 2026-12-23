"""Component providing support for Reolink number entities."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from reolink_aio.api import Chime, Host

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    ReolinkChannelCoordinatorEntity,
    ReolinkChannelEntityDescription,
    ReolinkChimeCoordinatorEntity,
    ReolinkChimeEntityDescription,
    ReolinkHostChimeCoordinatorEntity,
    ReolinkHostCoordinatorEntity,
    ReolinkHostEntityDescription,
)
from .util import ReolinkConfigEntry, ReolinkData, raise_translated_error

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ReolinkNumberEntityDescription(
    NumberEntityDescription,
    ReolinkChannelEntityDescription,
):
    """A class that describes number entities for a camera channel."""

    get_max_value: Callable[[Host, int, int | None], float] | None = None
    get_min_value: Callable[[Host, int, int | None], float] | None = None
    method: Callable[[Host, int, int | None, float], Any]
    mode: NumberMode = NumberMode.AUTO
    value: Callable[[Host, int, int | None], float | None]


@dataclass(frozen=True, kw_only=True)
class ReolinkSmartAINumberEntityDescription(
    NumberEntityDescription,
    ReolinkChannelEntityDescription,
):
    """A class that describes smart AI number entities."""

    smart_type: str
    method: Callable[[Host, int, int | None, int, float], Any]
    mode: NumberMode = NumberMode.AUTO
    value: Callable[[Host, int, int | None, int], float | None]


@dataclass(frozen=True, kw_only=True)
class ReolinkHostNumberEntityDescription(
    NumberEntityDescription,
    ReolinkHostEntityDescription,
):
    """A class that describes number entities for the host."""

    method: Callable[[Host, float], Any]
    mode: NumberMode = NumberMode.AUTO
    value: Callable[[Host], float | None]


@dataclass(frozen=True, kw_only=True)
class ReolinkChimeNumberEntityDescription(
    NumberEntityDescription,
    ReolinkChimeEntityDescription,
):
    """A class that describes number entities for a chime."""

    method: Callable[[Chime, float], Any]
    mode: NumberMode = NumberMode.AUTO
    value: Callable[[Chime], float | None]


NUMBER_ENTITIES = (
    ReolinkNumberEntityDescription(
        key="zoom",
        cmd_key="GetZoomFocus",
        cmd_id=294,
        translation_key="zoom",
        lens_entity=True,
        mode=NumberMode.SLIDER,
        native_step=1,
        get_min_value=lambda api, ch, sub: api.zoom_range(ch)["zoom"]["min"],
        get_max_value=lambda api, ch, sub: api.zoom_range(ch)["zoom"]["max"],
        supported=lambda api, ch, sub: api.supported(ch, "zoom", sub),
        value=lambda api, ch, sub: api.get_zoom(ch),
        method=lambda api, ch, sub, value: api.set_zoom(ch, int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="focus",
        cmd_key="GetZoomFocus",
        cmd_id=294,
        translation_key="focus",
        lens_entity=True,
        mode=NumberMode.SLIDER,
        native_step=1,
        get_min_value=lambda api, ch, sub: api.zoom_range(ch)["focus"]["min"],
        get_max_value=lambda api, ch, sub: api.zoom_range(ch)["focus"]["max"],
        supported=lambda api, ch, sub: api.supported(ch, "focus", sub),
        value=lambda api, ch, sub: api.get_focus(ch),
        method=lambda api, ch, sub, value: api.set_focus(ch, int(value)),
    ),
    # "Floodlight turn on brightness" controls the brightness of the floodlight when
    # it is turned on internally by the camera (see "select.floodlight_mode" entity)
    # or when using the "light.floodlight" entity.
    ReolinkNumberEntityDescription(
        key="floodlight_brightness",
        cmd_key="GetWhiteLed",
        cmd_id=[289, 438],
        translation_key="floodlight_brightness",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=1,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "floodLight", sub),
        value=lambda api, ch, sub: api.whiteled_brightness(ch),
        method=lambda api, ch, sub, value: api.set_whiteled(ch, brightness=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="floodlight_event_brightness",
        cmd_key="GetWhiteLed",
        cmd_id=[289, 438],
        translation_key="floodlight_event_brightness",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=1,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "floodlight_event", sub),
        value=lambda api, ch, sub: api.whiteled_event_brightness(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_floodlight(
            ch, event_brightness=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ir_brightness",
        cmd_key="208",
        translation_key="ir_brightness",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "ir_brightness", sub),
        value=lambda api, ch, sub: api.baichuan.ir_brightness(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_status_led(
            ch, ir_brightness=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="floodlight_event_on_time",
        cmd_key="GetWhiteLed",
        cmd_id=[289, 438],
        translation_key="floodlight_event_on_time",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        get_min_value=lambda api, ch, sub: api.whiteled_event_on_time_range(ch)[0],
        get_max_value=lambda api, ch, sub: api.whiteled_event_on_time_range(ch)[1],
        supported=lambda api, ch, sub: api.supported(ch, "floodlight_event", sub),
        value=lambda api, ch, sub: api.whiteled_event_on_time(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_floodlight(
            ch, event_on_time=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="floodlight_event_flash_time",
        cmd_key="GetWhiteLed",
        cmd_id=[289, 438],
        translation_key="floodlight_event_flash_time",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        get_min_value=lambda api, ch, sub: api.whiteled_event_flash_time_range(ch)[0],
        get_max_value=lambda api, ch, sub: api.whiteled_event_flash_time_range(ch)[1],
        supported=lambda api, ch, sub: api.supported(ch, "floodlight_event", sub),
        value=lambda api, ch, sub: api.whiteled_event_flash_time(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_floodlight(
            ch, event_flash_time=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="volume",
        cmd_key="GetAudioCfg",
        translation_key="volume",
        cmd_id=264,
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "volume", sub),
        value=lambda api, ch, sub: api.volume(ch),
        method=lambda api, ch, sub, value: api.set_volume(ch, volume=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="volume_speak",
        cmd_key="GetAudioCfg",
        cmd_id=264,
        translation_key="volume_speak",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "volume_speak", sub),
        value=lambda api, ch, sub: api.volume_speak(ch),
        method=lambda api, ch, sub, value: api.set_volume(ch, volume_speak=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="volume_doorbell",
        cmd_key="GetAudioCfg",
        cmd_id=264,
        translation_key="volume_doorbell",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "volume_doorbell", sub),
        value=lambda api, ch, sub: api.volume_doorbell(ch),
        method=lambda api, ch, sub, value: api.set_volume(
            ch, volume_doorbell=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="audio_noise_reduction",
        cmd_key="439",
        translation_key="audio_noise_reduction",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=5,
        supported=lambda api, ch, sub: api.supported(ch, "noise_reduction", sub),
        value=lambda api, ch, sub: api.baichuan.audio_noise_reduction(ch),
        method=lambda api, ch, sub, value: api.baichuan.SetAudioNoise(ch, int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="guard_return_time",
        cmd_key="GetPtzGuard",
        translation_key="guard_return_time",
        lens_entity=True,
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=10,
        native_max_value=300,
        supported=lambda api, ch, sub: api.supported(ch, "ptz_guard", sub),
        value=lambda api, ch, sub: api.ptz_guard_time(ch, sub),
        method=lambda api, ch, sub, value: api.set_ptz_guard(ch, sub, time=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="motion_sensitivity",
        cmd_key="GetMdAlarm",
        translation_key="motion_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=1,
        native_max_value=50,
        supported=lambda api, ch, sub: api.supported(ch, "md_sensitivity", sub),
        value=lambda api, ch, sub: api.md_sensitivity(ch),
        method=lambda api, ch, sub, value: api.set_md_sensitivity(ch, int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="pir_sensitivity",
        cmd_key="GetPirInfo",
        cmd_id=212,
        translation_key="pir_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=1,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "PIR", sub),
        value=lambda api, ch, sub: api.pir_sensitivity(ch),
        method=lambda api, ch, sub, value: api.set_pir(ch, sensitivity=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="pir_interval",
        cmd_key="GetPirInfo",
        cmd_id=212,
        translation_key="pir_interval",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_step=1,
        native_min_value=5,
        native_max_value=120,
        supported=lambda api, ch, sub: api.supported(ch, "PIR_interval", sub),
        value=lambda api, ch, sub: api.pir_interval(ch),
        method=lambda api, ch, sub, value: api.set_pir(ch, interval=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="ai_face_sensititvity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_face_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_face", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "face"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "face"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_person_sensititvity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_person_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_people", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "people"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "people"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_vehicle_sensititvity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_vehicle_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_vehicle", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "vehicle"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "vehicle"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_non_motor_vehicle_sensitivity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_non_motor_vehicle_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_non-motor vehicle", sub)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "non-motor vehicle"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "non-motor vehicle"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_package_sensititvity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_package_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_package", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "package"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "package"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_pet_sensititvity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_pet_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_dog_cat", any_sub=True)
            and not api.supported(ch, "ai_animal", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "dog_cat"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "dog_cat"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_pet_sensititvity",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_animal_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_sensitivity", sub)
            and api.supported(ch, "ai_animal", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_sensitivity(ch, "dog_cat"),
        method=lambda api, ch, sub, value: api.set_ai_sensitivity(
            ch, int(value), "dog_cat"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="cry_sensitivity",
        cmd_key="299",
        translation_key="cry_sensitivity",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=1,
        native_max_value=5,
        supported=lambda api, ch, sub: api.supported(ch, "ai_cry", sub),
        value=lambda api, ch, sub: api.baichuan.cry_sensitivity(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_cry_detection(
            ch, int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_face_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_face_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_face", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "face"),
        method=lambda api, ch, sub, value: api.set_ai_delay(ch, int(value), "face"),
    ),
    ReolinkNumberEntityDescription(
        key="ai_person_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_person_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_people", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "people"),
        method=lambda api, ch, sub, value: api.set_ai_delay(ch, int(value), "people"),
    ),
    ReolinkNumberEntityDescription(
        key="ai_non_motor_vehicle_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_non_motor_vehicle_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_non-motor vehicle", sub)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "non-motor vehicle"),
        method=lambda api, ch, sub, value: api.set_ai_delay(
            ch, int(value), "non-motor vehicle"
        ),
    ),
    ReolinkNumberEntityDescription(
        key="ai_vehicle_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_vehicle_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_vehicle", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "vehicle"),
        method=lambda api, ch, sub, value: api.set_ai_delay(ch, int(value), "vehicle"),
    ),
    ReolinkNumberEntityDescription(
        key="ai_package_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_package_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_package", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "package"),
        method=lambda api, ch, sub, value: api.set_ai_delay(ch, int(value), "package"),
    ),
    ReolinkNumberEntityDescription(
        key="ai_pet_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_pet_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_dog_cat", any_sub=True)
            and not api.supported(ch, "ai_animal", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "dog_cat"),
        method=lambda api, ch, sub, value: api.set_ai_delay(ch, int(value), "dog_cat"),
    ),
    ReolinkNumberEntityDescription(
        key="ai_pet_delay",
        cmd_key="GetAiAlarm",
        cmd_id=342,
        translation_key="ai_animal_delay",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=8,
        supported=lambda api, ch, sub: (
            api.supported(ch, "ai_delay", sub)
            and api.supported(ch, "ai_animal", any_sub=True)
        ),
        value=lambda api, ch, sub: api.ai_delay(ch, "dog_cat"),
        method=lambda api, ch, sub, value: api.set_ai_delay(ch, int(value), "dog_cat"),
    ),
    ReolinkNumberEntityDescription(
        key="auto_quick_reply_time",
        cmd_key="GetAutoReply",
        translation_key="auto_quick_reply_time",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=1,
        native_max_value=60,
        supported=lambda api, ch, sub: api.supported(ch, "quick_reply", sub),
        value=lambda api, ch, sub: api.quick_reply_time(ch),
        method=lambda api, ch, sub, value: api.set_quick_reply(ch, time=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="auto_track_limit_left",
        cmd_key="GetPtzTraceSection",
        translation_key="auto_track_limit_left",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=-1,
        native_max_value=6000,
        supported=lambda api, ch, sub: api.supported(ch, "auto_track_limit", sub),
        value=lambda api, ch, sub: api.auto_track_limit_left(ch),
        method=lambda api, ch, sub, value: api.set_auto_track_limit(
            ch, left=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="auto_track_limit_right",
        cmd_key="GetPtzTraceSection",
        translation_key="auto_track_limit_right",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=-1,
        native_max_value=6000,
        supported=lambda api, ch, sub: api.supported(ch, "auto_track_limit", sub),
        value=lambda api, ch, sub: api.auto_track_limit_right(ch),
        method=lambda api, ch, sub, value: api.set_auto_track_limit(
            ch, right=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="auto_track_disappear_time",
        cmd_key="GetAiCfg",
        translation_key="auto_track_disappear_time",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=1,
        native_max_value=60,
        supported=lambda api, ch, sub: api.supported(
            ch, "auto_track_disappear_time", sub
        ),
        value=lambda api, ch, sub: api.auto_track_disappear_time(ch),
        method=lambda api, ch, sub, value: api.set_auto_tracking(
            ch, disappear_time=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="auto_track_stop_time",
        cmd_key="GetAiCfg",
        translation_key="auto_track_stop_time",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=1,
        native_max_value=60,
        supported=lambda api, ch, sub: api.supported(ch, "auto_track_stop_time", sub),
        value=lambda api, ch, sub: api.auto_track_stop_time(ch),
        method=lambda api, ch, sub, value: api.set_auto_tracking(
            ch, stop_time=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="day_night_switch_threshold",
        cmd_key="GetIsp",
        translation_key="day_night_switch_threshold",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "dayNightThreshold", sub),
        value=lambda api, ch, sub: api.daynight_threshold(ch),
        method=lambda api, ch, sub, value: api.set_daynight_threshold(ch, int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="image_brightness",
        cmd_key="GetImage",
        cmd_id=[26, 78],
        translation_key="image_brightness",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=255,
        supported=lambda api, ch, sub: api.supported(ch, "isp_bright", sub),
        value=lambda api, ch, sub: api.image_brightness(ch),
        method=lambda api, ch, sub, value: api.set_image(ch, bright=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="image_contrast",
        cmd_key="GetImage",
        cmd_id=[26, 78],
        translation_key="image_contrast",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=255,
        supported=lambda api, ch, sub: api.supported(ch, "isp_contrast", sub),
        value=lambda api, ch, sub: api.image_contrast(ch),
        method=lambda api, ch, sub, value: api.set_image(ch, contrast=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="image_saturation",
        cmd_key="GetImage",
        cmd_id=[26, 78],
        translation_key="image_saturation",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=255,
        supported=lambda api, ch, sub: api.supported(ch, "isp_satruation", sub),
        value=lambda api, ch, sub: api.image_saturation(ch),
        method=lambda api, ch, sub, value: api.set_image(ch, saturation=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="image_sharpness",
        cmd_key="GetImage",
        cmd_id=[26, 78],
        translation_key="image_sharpness",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=255,
        supported=lambda api, ch, sub: api.supported(ch, "isp_sharpen", sub),
        value=lambda api, ch, sub: api.image_sharpness(ch),
        method=lambda api, ch, sub, value: api.set_image(ch, sharpen=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="image_hue",
        cmd_key="GetImage",
        cmd_id=[26, 78],
        translation_key="image_hue",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=255,
        supported=lambda api, ch, sub: api.supported(ch, "isp_hue", sub),
        value=lambda api, ch, sub: api.image_hue(ch),
        method=lambda api, ch, sub, value: api.set_image(ch, hue=int(value)),
    ),
    ReolinkNumberEntityDescription(
        key="pre_record_time",
        cmd_key="594",
        translation_key="pre_record_time",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=2,
        native_max_value=10,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        supported=lambda api, ch, sub: api.supported(ch, "pre_record", sub),
        value=lambda api, ch, sub: api.baichuan.pre_record_time(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_pre_recording(
            ch, time=int(value)
        ),
    ),
    ReolinkNumberEntityDescription(
        key="pre_record_battery_stop",
        cmd_key="594",
        translation_key="pre_record_battery_stop",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=10,
        native_max_value=80,
        native_unit_of_measurement=PERCENTAGE,
        supported=lambda api, ch, sub: api.supported(ch, "pre_record", sub),
        value=lambda api, ch, sub: api.baichuan.pre_record_battery_stop(ch),
        method=lambda api, ch, sub, value: api.baichuan.set_pre_recording(
            ch, battery_stop=int(value)
        ),
    ),
)

SMART_AI_NUMBER_ENTITIES = (
    ReolinkSmartAINumberEntityDescription(
        key="crossline_sensitivity",
        smart_type="crossline",
        cmd_key="527",
        cmd_id=527,
        translation_key="crossline_sensitivity",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "ai_crossline", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_sensitivity(
            ch, "crossline", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "crossline", loc, sensitivity=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="intrusion_sensitivity",
        smart_type="intrusion",
        cmd_key="529",
        cmd_id=529,
        translation_key="intrusion_sensitivity",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "ai_intrusion", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_sensitivity(
            ch, "intrusion", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "intrusion", loc, sensitivity=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="linger_sensitivity",
        smart_type="loitering",
        cmd_key="531",
        cmd_id=531,
        translation_key="linger_sensitivity",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "ai_linger", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_sensitivity(
            ch, "loitering", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "loitering", loc, sensitivity=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="forgotten_item_sensitivity",
        smart_type="legacy",
        cmd_key="549",
        cmd_id=549,
        translation_key="forgotten_item_sensitivity",
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "ai_forgotten_item", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_sensitivity(
            ch, "legacy", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "legacy", loc, sensitivity=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="taken_item_sensitivity",
        smart_type="loss",
        cmd_key="551",
        cmd_id=551,
        translation_key="taken_item_sensitivity",
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api, ch, sub: api.supported(ch, "ai_taken_item", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_sensitivity(
            ch, "loss", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "loss", loc, sensitivity=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="intrusion_delay",
        smart_type="intrusion",
        cmd_key="529",
        cmd_id=529,
        translation_key="intrusion_delay",
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=10,
        supported=lambda api, ch, sub: api.supported(ch, "ai_intrusion", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_delay(
            ch, "intrusion", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "intrusion", loc, delay=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="linger_delay",
        smart_type="loitering",
        cmd_key="531",
        cmd_id=531,
        translation_key="linger_delay",
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=1,
        native_max_value=10,
        supported=lambda api, ch, sub: api.supported(ch, "ai_linger", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_delay(
            ch, "loitering", loc
        ),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "loitering", loc, delay=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="forgotten_item_delay",
        smart_type="legacy",
        cmd_key="549",
        cmd_id=549,
        translation_key="forgotten_item_delay",
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=1,
        native_max_value=30,
        supported=lambda api, ch, sub: api.supported(ch, "ai_forgotten_item", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_delay(ch, "legacy", loc),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "legacy", loc, delay=int(value)
        ),
    ),
    ReolinkSmartAINumberEntityDescription(
        key="taken_item_delay",
        smart_type="loss",
        cmd_key="551",
        cmd_id=551,
        translation_key="taken_item_delay",
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=1,
        native_max_value=30,
        supported=lambda api, ch, sub: api.supported(ch, "ai_taken_item", sub),
        value=lambda api, ch, sub, loc: api.baichuan.smart_ai_delay(ch, "loss", loc),
        method=lambda api, ch, sub, loc, value: api.baichuan.set_smart_ai(
            ch, "loss", loc, delay=int(value)
        ),
    ),
)

HOST_NUMBER_ENTITIES = (
    ReolinkHostNumberEntityDescription(
        key="alarm_volume",
        cmd_key="GetDeviceAudioCfg",
        translation_key="alarm_volume",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api: api.supported(None, "hub_audio"),
        value=lambda api: api.alarm_volume,
        method=lambda api, value: api.set_hub_audio(alarm_volume=int(value)),
    ),
    ReolinkHostNumberEntityDescription(
        key="message_volume",
        cmd_key="GetDeviceAudioCfg",
        translation_key="message_volume",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=100,
        supported=lambda api: api.supported(None, "hub_audio"),
        value=lambda api: api.message_volume,
        method=lambda api, value: api.set_hub_audio(message_volume=int(value)),
    ),
)

CHIME_NUMBER_ENTITIES = (
    ReolinkChimeNumberEntityDescription(
        key="volume",
        cmd_key="DingDongOpt",
        translation_key="volume",
        entity_category=EntityCategory.CONFIG,
        native_step=1,
        native_min_value=0,
        native_max_value=4,
        value=lambda chime: chime.volume,
        method=lambda chime, value: chime.set_option(volume=int(value)),
    ),
    ReolinkChimeNumberEntityDescription(
        key="silent_time",
        cmd_key="609",
        translation_key="silent_time",
        entity_category=EntityCategory.CONFIG,
        device_class=NumberDeviceClass.DURATION,
        native_step=1,
        native_min_value=0,
        native_max_value=720,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value=lambda chime: int(chime.silent_time / 60),
        method=lambda chime, value: chime.set_silent_time(time=int(value * 60)),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ReolinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Reolink number entities."""
    reolink_data: ReolinkData = config_entry.runtime_data
    api = reolink_data.host.api

    entities: list[NumberEntity] = [
        ReolinkNumberEntity(reolink_data, channel, sub_channel, entity_description)
        for entity_description in NUMBER_ENTITIES
        for channel in api.stream_channels
        for sub_channel in api.sub_channels(channel)
        if entity_description.supported(api, channel, sub_channel)
    ]
    entities.extend(
        ReolinkSmartAINumberEntity(
            reolink_data, channel, sub_channel, location, entity_description
        )
        for entity_description in SMART_AI_NUMBER_ENTITIES
        for channel in api.stream_channels
        for sub_channel in api.sub_channels(channel)
        for location in api.baichuan.smart_location_list(
            channel, entity_description.smart_type
        )
        if entity_description.supported(api, channel, sub_channel)
    )
    entities.extend(
        ReolinkHostNumberEntity(reolink_data, entity_description)
        for entity_description in HOST_NUMBER_ENTITIES
        if entity_description.supported(api)
    )
    entities.extend(
        ReolinkChimeNumberEntity(reolink_data, chime, entity_description)
        for entity_description in CHIME_NUMBER_ENTITIES
        for chime in api.chime_list
        if chime.channel is not None
    )
    entities.extend(
        ReolinkHostChimeNumberEntity(reolink_data, chime, entity_description)
        for entity_description in CHIME_NUMBER_ENTITIES
        for chime in api.chime_list
        if chime.channel is None
    )
    async_add_entities(entities)


class ReolinkNumberEntity(ReolinkChannelCoordinatorEntity, NumberEntity):
    """Base number entity class for Reolink IP cameras."""

    entity_description: ReolinkNumberEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        entity_description: ReolinkNumberEntityDescription,
    ) -> None:
        """Initialize Reolink number entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel, sub_channel)

        if entity_description.get_min_value is not None:
            self._attr_native_min_value = entity_description.get_min_value(
                self._host.api, channel, sub_channel
            )
        if entity_description.get_max_value is not None:
            self._attr_native_max_value = entity_description.get_max_value(
                self._host.api, channel, sub_channel
            )
        self._attr_mode = entity_description.mode

    @property
    @override
    def native_value(self) -> float | None:
        """State of the number entity."""
        return self.entity_description.value(
            self._host.api, self._channel, self._sub_channel
        )

    @raise_translated_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        await self.entity_description.method(
            self._host.api, self._channel, self._sub_channel, value
        )
        self.async_write_ha_state()


class ReolinkSmartAINumberEntity(ReolinkChannelCoordinatorEntity, NumberEntity):
    """Base smart AI number entity class for Reolink IP cameras."""

    entity_description: ReolinkSmartAINumberEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        sub_channel: int | None,
        location: int,
        entity_description: ReolinkSmartAINumberEntityDescription,
    ) -> None:
        """Initialize Reolink number entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel, sub_channel)

        unique_index = self._host.api.baichuan.smart_ai_index(
            channel, entity_description.smart_type, location
        )
        self._attr_unique_id = f"{self._attr_unique_id}_{unique_index}"

        self._location = location
        self._attr_mode = entity_description.mode
        self._attr_translation_placeholders = {
            "zone_name": self._host.api.baichuan.smart_ai_name(
                channel, entity_description.smart_type, location
            )
        }

    @property
    @override
    def native_value(self) -> float | None:
        """State of the number entity."""
        return self.entity_description.value(
            self._host.api, self._channel, self._sub_channel, self._location
        )

    @raise_translated_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        await self.entity_description.method(
            self._host.api, self._channel, self._sub_channel, self._location, value
        )
        self.async_write_ha_state()


class ReolinkHostNumberEntity(ReolinkHostCoordinatorEntity, NumberEntity):
    """Base number entity class for Reolink Host."""

    entity_description: ReolinkHostNumberEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        entity_description: ReolinkHostNumberEntityDescription,
    ) -> None:
        """Initialize Reolink number entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data)

        self._attr_mode = entity_description.mode

    @property
    @override
    def native_value(self) -> float | None:
        """State of the number entity."""
        return self.entity_description.value(self._host.api)

    @raise_translated_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        await self.entity_description.method(self._host.api, value)
        self.async_write_ha_state()


class ReolinkChimeNumberEntity(ReolinkChimeCoordinatorEntity, NumberEntity):
    """Base number entity class for Reolink chimes connected through a camera."""

    entity_description: ReolinkChimeNumberEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        chime: Chime,
        entity_description: ReolinkChimeNumberEntityDescription,
    ) -> None:
        """Initialize Reolink chime number entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data, chime)

        self._attr_mode = entity_description.mode

    @property
    @override
    def native_value(self) -> float | None:
        """State of the number entity."""
        return self.entity_description.value(self._chime)

    @raise_translated_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        await self.entity_description.method(self._chime, value)
        self.async_write_ha_state()


class ReolinkHostChimeNumberEntity(ReolinkHostChimeCoordinatorEntity, NumberEntity):
    """Base number entity class for Reolink chimes connected to the host."""

    entity_description: ReolinkChimeNumberEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        chime: Chime,
        entity_description: ReolinkChimeNumberEntityDescription,
    ) -> None:
        """Initialize Reolink chime number entity."""
        self.entity_description = entity_description
        super().__init__(reolink_data, chime)

        self._attr_mode = entity_description.mode

    @property
    @override
    def native_value(self) -> float | None:
        """State of the number entity."""
        return self.entity_description.value(self._chime)

    @raise_translated_error
    @override
    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        await self.entity_description.method(self._chime, value)
        self.async_write_ha_state()
