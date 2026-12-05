"""Provides a sensor for Home Connect."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
from typing import cast, override

from aiohomeconnect.model import ApplianceType, Event, EventKey, StatusKey

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfRatio, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util, slugify

from .common import setup_home_connect_entry
from .const import (
    APPLIANCES_WITH_PROGRAMS,
    BSH_OPERATION_STATE_DELAYED_START,
    BSH_OPERATION_STATE_FINISHED,
    BSH_OPERATION_STATE_PAUSE,
    BSH_OPERATION_STATE_RUN,
    UNIT_MAP,
)
from .coordinator import HomeConnectApplianceCoordinator, HomeConnectConfigEntry
from .entity import HomeConnectEntity, constraint_fetcher

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

EVENT_OPTIONS = ["confirmed", "off", "present"]

REFRIGERATION_APPLIANCE_TYPES = (
    ApplianceType.FREEZER,
    ApplianceType.FRIDGE_FREEZER,
    ApplianceType.REFRIGERATOR,
    ApplianceType.WINE_COOLER,
)
REFRIGERATION_DOOR_STATUS_KEYS = (
    StatusKey.REFRIGERATION_COMMON_DOOR_BOTTLE_COOLER,
    StatusKey.REFRIGERATION_COMMON_DOOR_CHILLER_COMMON,
    StatusKey.REFRIGERATION_COMMON_DOOR_CHILLER,
    StatusKey.REFRIGERATION_COMMON_DOOR_CHILLER_LEFT,
    StatusKey.REFRIGERATION_COMMON_DOOR_CHILLER_RIGHT,
    StatusKey.REFRIGERATION_COMMON_DOOR_FLEX_COMPARTMENT,
    StatusKey.REFRIGERATION_COMMON_DOOR_FREEZER,
    StatusKey.REFRIGERATION_COMMON_DOOR_REFRIGERATOR,
    StatusKey.REFRIGERATION_COMMON_DOOR_WINE_COMPARTMENT,
)


@dataclass(frozen=True, kw_only=True)
class HomeConnectSensorEntityDescription(
    SensorEntityDescription,
):
    """Entity Description class for sensors."""

    default_value: str | None = None
    appliance_types: tuple[ApplianceType, ...] | None = None
    fetch_unit: bool = False
    value_fn: Callable[[str | float], StateType | datetime] | None = None


BSH_PROGRAM_SENSORS = (
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_OPTION_REMAINING_PROGRAM_TIME,
        device_class=SensorDeviceClass.TIMESTAMP,
        translation_key="program_finish_time",
        appliance_types=(
            ApplianceType.COFFEE_MAKER,
            ApplianceType.COOK_PROCESSOR,
            ApplianceType.DISHWASHER,
            ApplianceType.DRYER,
            ApplianceType.MICROWAVE,
            ApplianceType.HOOD,
            ApplianceType.OVEN,
            ApplianceType.WASHER,
            ApplianceType.WASHER_DRYER,
        ),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_OPTION_ELAPSED_PROGRAM_TIME,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        translation_key="program_running_time",
        # Limit state changes to one per minute
        value_fn=lambda elapsed: round(cast(float, elapsed) / 60),
        appliance_types=(ApplianceType.HOOD, ApplianceType.OVEN),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_OPTION_PROGRAM_PROGRESS,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        translation_key="program_progress",
        appliance_types=APPLIANCES_WITH_PROGRAMS,
    ),
)

SENSORS = (
    HomeConnectSensorEntityDescription(
        key=StatusKey.BSH_COMMON_OPERATION_STATE,
        device_class=SensorDeviceClass.ENUM,
        options=[
            "inactive",
            "ready",
            "delayedstart",
            "run",
            "pause",
            "actionrequired",
            "finished",
            "error",
            "aborting",
        ],
        translation_key="operation_state",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.BSH_COMMON_DOOR_STATE,
        device_class=SensorDeviceClass.ENUM,
        options=[
            "closed",
            "locked",
            "open",
        ],
        translation_key="door",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_COFFEE,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="coffee_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_POWDER_COFFEE,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="powder_coffee_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_HOT_WATER,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        device_class=SensorDeviceClass.VOLUME,
        translation_key="hot_water_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_HOT_WATER_CUPS,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="hot_water_cups_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_HOT_MILK,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="hot_milk_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_FROTHY_MILK,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="frothy_milk_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_MILK,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="milk_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_COFFEE_AND_MILK,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="coffee_and_milk_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_COFFEE_MAKER_BEVERAGE_COUNTER_RISTRETTO_ESPRESSO,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        translation_key="ristretto_espresso_counter",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.BSH_COMMON_BATTERY_LEVEL,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.BSH_COMMON_VIDEO_CAMERA_STATE,
        device_class=SensorDeviceClass.ENUM,
        options=[
            "disabled",
            "sleeping",
            "ready",
            "streaminglocal",
            "streamingcloud",
            "streaminglocalancloud",
            "error",
        ],
        translation_key="camera_state",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.CONSUMER_PRODUCTS_CLEANING_ROBOT_LAST_SELECTED_MAP,
        device_class=SensorDeviceClass.ENUM,
        options=[
            "tempmap",
            "map1",
            "map2",
            "map3",
        ],
        translation_key="last_selected_map",
    ),
    HomeConnectSensorEntityDescription(
        key=StatusKey.COOKING_OVEN_CURRENT_CAVITY_TEMPERATURE,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key="oven_current_cavity_temperature",
        fetch_unit=True,
    ),
)

EVENT_SENSORS = (
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_EVENT_PROGRAM_ABORTED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="program_aborted",
        appliance_types=(
            ApplianceType.DISHWASHER,
            ApplianceType.MICROWAVE,
            ApplianceType.CLEANING_ROBOT,
            ApplianceType.COOK_PROCESSOR,
        ),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_EVENT_PROGRAM_FINISHED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="program_finished",
        appliance_types=(
            ApplianceType.OVEN,
            ApplianceType.DISHWASHER,
            ApplianceType.WASHER,
            ApplianceType.DRYER,
            ApplianceType.MICROWAVE,
            ApplianceType.WASHER_DRYER,
            ApplianceType.CLEANING_ROBOT,
            ApplianceType.COOK_PROCESSOR,
        ),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_EVENT_ALARM_CLOCK_ELAPSED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="alarm_clock_elapsed",
        appliance_types=(ApplianceType.OVEN, ApplianceType.HOB),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_EVENT_FAVORITE_001_EXTERNAL_TRIGGER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="favorite_short_press",
        appliance_types=(ApplianceType.HOOD, ApplianceType.HOB),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.BSH_COMMON_EVENT_FAVORITE_002_EXTERNAL_TRIGGER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="favorite_long_press",
        appliance_types=(ApplianceType.HOOD, ApplianceType.HOB),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.COOKING_OVEN_EVENT_PREHEAT_FINISHED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="preheat_finished",
        appliance_types=(ApplianceType.OVEN, ApplianceType.HOB),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.COOKING_OVEN_EVENT_REGULAR_PREHEAT_FINISHED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="regular_preheat_finished",
        appliance_types=(ApplianceType.OVEN,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.LAUNDRY_CARE_DRYER_EVENT_DRYING_PROCESS_FINISHED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="drying_process_finished",
        appliance_types=(ApplianceType.DRYER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_MACHINE_CARE_AND_FILTER_CLEANING_REMINDER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="machine_care_and_filter_cleaning_reminder",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_MACHINE_CARE_AND_LOW_MAINTENANCE_FILTER_CLEANING_REMINDER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="machine_care_and_low_maintenance_filter_cleaning_reminder",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_MACHINE_CARE_REMINDER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="machine_care_reminder",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_PROGRAM_BLOCKED_SALT_LACK,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="program_blocked_salt_lack",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_SALT_LACK,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="salt_lack",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_SALT_NEARLY_EMPTY,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="salt_nearly_empty",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_RINSE_AID_LACK,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="rinse_aid_lack",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_RINSE_AID_NEARLY_EMPTY,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="rinse_aid_nearly_empty",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.DISHCARE_DISHWASHER_EVENT_SMART_FILTER_CLEANING_REMINDER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="smart_filter_cleaning_reminder",
        appliance_types=(ApplianceType.DISHWASHER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_BEAN_CONTAINER_EMPTY,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="bean_container_empty",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_WATER_TANK_EMPTY,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="water_tank_empty",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DRIP_TRAY_FULL,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="drip_tray_full",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_KEEP_MILK_TANK_COOL,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="keep_milk_tank_cool",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DESCALING_IN_20_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="descaling_in_20_cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DESCALING_IN_15_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="descaling_in_15_cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DESCALING_IN_10_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="descaling_in_10_cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DESCALING_IN_5_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="descaling_in_5_cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_SHOULD_BE_DESCALED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_should_be_descaled",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_DESCALING_OVERDUE,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_descaling_overdue",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_DESCALING_BLOCKAGE,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_descaling_blockage",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_SHOULD_BE_CLEANED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_should_be_cleaned",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_CLEANING_OVERDUE,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_cleaning_overdue",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_CALC_N_CLEAN_IN_20_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="calc_n_clean_in20cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_CALC_N_CLEAN_IN_15_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="calc_n_clean_in15cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_CALC_N_CLEAN_IN_10_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="calc_n_clean_in10cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_CALC_N_CLEAN_IN_5_CUPS,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="calc_n_clean_in5cups",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_SHOULD_BE_CALC_N_CLEANED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_should_be_calc_n_cleaned",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_CALC_N_CLEAN_OVERDUE,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_calc_n_clean_overdue",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_COFFEE_MAKER_EVENT_DEVICE_CALC_N_CLEAN_BLOCKAGE,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="device_calc_n_clean_blockage",
        appliance_types=(ApplianceType.COFFEE_MAKER,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.REFRIGERATION_FRIDGE_FREEZER_EVENT_DOOR_ALARM_FREEZER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="freezer_door_alarm",
        appliance_types=(ApplianceType.FRIDGE_FREEZER, ApplianceType.FREEZER),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.REFRIGERATION_FRIDGE_FREEZER_EVENT_DOOR_ALARM_REFRIGERATOR,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="refrigerator_door_alarm",
        appliance_types=(ApplianceType.FRIDGE_FREEZER, ApplianceType.REFRIGERATOR),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.REFRIGERATION_FRIDGE_FREEZER_EVENT_TEMPERATURE_ALARM_FREEZER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="freezer_temperature_alarm",
        appliance_types=(ApplianceType.FRIDGE_FREEZER, ApplianceType.FREEZER),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_CLEANING_ROBOT_EVENT_EMPTY_DUST_BOX_AND_CLEAN_FILTER,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="empty_dust_box_and_clean_filter",
        appliance_types=(ApplianceType.CLEANING_ROBOT,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_CLEANING_ROBOT_EVENT_ROBOT_IS_STUCK,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="robot_is_stuck",
        appliance_types=(ApplianceType.CLEANING_ROBOT,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.CONSUMER_PRODUCTS_CLEANING_ROBOT_EVENT_DOCKING_STATION_NOT_FOUND,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="docking_station_not_found",
        appliance_types=(ApplianceType.CLEANING_ROBOT,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.LAUNDRY_CARE_WASHER_EVENT_I_DOS_1_FILL_LEVEL_POOR,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="poor_i_dos_1_fill_level",
        appliance_types=(ApplianceType.WASHER, ApplianceType.WASHER_DRYER),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.LAUNDRY_CARE_WASHER_EVENT_I_DOS_2_FILL_LEVEL_POOR,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="poor_i_dos_2_fill_level",
        appliance_types=(ApplianceType.WASHER, ApplianceType.WASHER_DRYER),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.COOKING_COMMON_EVENT_HOOD_GREASE_FILTER_MAX_SATURATION_NEARLY_REACHED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="grease_filter_max_saturation_nearly_reached",
        appliance_types=(ApplianceType.HOOD,),
    ),
    HomeConnectSensorEntityDescription(
        key=EventKey.COOKING_COMMON_EVENT_HOOD_GREASE_FILTER_MAX_SATURATION_REACHED,
        device_class=SensorDeviceClass.ENUM,
        options=EVENT_OPTIONS,
        default_value="off",
        translation_key="grease_filter_max_saturation_reached",
        appliance_types=(ApplianceType.HOOD,),
    ),
)


def _has_compartment_doors(
    appliance_coordinator: HomeConnectApplianceCoordinator,
) -> bool:
    """Return whether a refrigeration appliance reports its compartment doors.

    Their generic door state doesn't follow the doors, unlike the compartment ones.
    """
    data = appliance_coordinator.data
    return data.info.type in REFRIGERATION_APPLIANCE_TYPES and any(
        key in data.status for key in REFRIGERATION_DOOR_STATUS_KEYS
    )


def _get_entities_for_appliance(
    appliance_coordinator: HomeConnectApplianceCoordinator,
) -> list[HomeConnectEntity]:
    """Get a list of entities."""
    disable_door_state = _has_compartment_doors(appliance_coordinator)
    return [
        *[
            HomeConnectEventSensor(appliance_coordinator, description)
            for description in EVENT_SENSORS
            if description.appliance_types
            and appliance_coordinator.data.info.type in description.appliance_types
        ],
        *[
            (
                HomeConnectProgramFinishTimeSensor
                if desc.key == EventKey.BSH_COMMON_OPTION_REMAINING_PROGRAM_TIME
                else HomeConnectProgramSensor
            )(appliance_coordinator, desc)
            for desc in BSH_PROGRAM_SENSORS
            if desc.appliance_types
            and appliance_coordinator.data.info.type in desc.appliance_types
        ],
        *[
            HomeConnectSensor(
                appliance_coordinator,
                replace(description, entity_registry_enabled_default=False)
                if disable_door_state
                and description.key == StatusKey.BSH_COMMON_DOOR_STATE
                else description,
            )
            for description in SENSORS
            if description.key in appliance_coordinator.data.status
        ],
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HomeConnectConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Home Connect sensor."""
    setup_home_connect_entry(
        hass,
        entry,
        _get_entities_for_appliance,
        async_add_entities,
    )


class HomeConnectSensor(HomeConnectEntity, SensorEntity):
    """Sensor class for Home Connect."""

    entity_description: HomeConnectSensorEntityDescription

    @property
    @override
    def available(self) -> bool:
        """Return whether the sensor has its required unit."""
        return super().available and (
            not self.entity_description.fetch_unit
            or self.native_unit_of_measurement is not None
        )

    @override
    def update_native_value(self) -> None:
        """Set the value of the sensor."""
        status = self.appliance.status[cast(StatusKey, self.bsh_key)].value
        self._update_native_value(status)

    def _update_native_value(self, status: str | float | None) -> None:
        """Set the value of the sensor based on the given value."""
        if status is None:
            self._attr_native_value = None
            return
        if self.entity_description.value_fn:
            self._attr_native_value = self.entity_description.value_fn(status)
            return
        match self.device_class:
            case SensorDeviceClass.ENUM:
                # Value comes back as an enum, we only really care about the
                # last part, so split it off
                # https://developer.home-connect.com/docs/status/operation_state
                self._attr_native_value = slugify(cast(str, status).split(".")[-1])
            case _:
                self._attr_native_value = status

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        if self.entity_description.fetch_unit:
            data = self.appliance.status[cast(StatusKey, self.bsh_key)]
            if data.unit:
                self._attr_native_unit_of_measurement = UNIT_MAP.get(
                    data.unit, data.unit
                )
            else:
                await self.fetch_unit()

    @constraint_fetcher
    async def fetch_unit(self) -> None:
        """Fetch the unit of measurement."""
        data = await self.coordinator.client.get_status_value(
            self.appliance.info.ha_id, status_key=cast(StatusKey, self.bsh_key)
        )
        if data.unit:
            self._attr_native_unit_of_measurement = UNIT_MAP.get(data.unit, data.unit)


class HomeConnectProgramSensor(HomeConnectSensor):
    """Sensor class for Home Connect running program information."""

    @override
    async def async_added_to_hass(self) -> None:
        """Register listener."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(
                self._handle_operation_state_event,
                EventKey.BSH_COMMON_STATUS_OPERATION_STATE,
            )
        )

    @callback
    def _handle_operation_state_event(self) -> None:
        """Update status when an event for the entity is received."""
        if not self.program_running:
            # reset the value when the program is not running, paused or finished
            self._attr_native_value = None
        self.async_write_ha_state()

    @property
    def program_running(self) -> bool:
        """Return whether a program is running, paused or finished."""
        status = self.appliance.status.get(StatusKey.BSH_COMMON_OPERATION_STATE)
        return status is not None and status.value in [
            BSH_OPERATION_STATE_DELAYED_START,
            BSH_OPERATION_STATE_RUN,
            BSH_OPERATION_STATE_PAUSE,
            BSH_OPERATION_STATE_FINISHED,
        ]

    @property
    @override
    def available(self) -> bool:
        """Return true if the sensor is available."""
        # These sensors are only available if the program is
        # running, paused or finished. Otherwise, some sensors
        # report erroneous values.
        return super().available and self.program_running

    @override
    def update_native_value(self) -> None:
        """Update the program sensor's status."""
        event = self.appliance.events.get(cast(EventKey, self.bsh_key))
        self._update_native_value(event.value if event else None)


class HomeConnectProgramFinishTimeSensor(HomeConnectProgramSensor):
    """Sensor class for Home Connect program finish time."""

    # Reported events with the time they point to, calculated when received,
    # so updating the entity again doesn't shift the finish time
    _start: tuple[Event, datetime] | None = None
    _finish: tuple[Event, datetime] | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Register listener."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(
                self._handle_coordinator_update,
                EventKey.BSH_COMMON_OPTION_START_IN_RELATIVE,
            )
        )

    @callback
    @override
    def _handle_operation_state_event(self) -> None:
        """Update the finish time when the operation state changes."""
        self.update_native_value()
        super()._handle_operation_state_event()

    @override
    def update_native_value(self) -> None:
        """Update the program finish time."""
        events = self.appliance.events
        now = dt_util.utcnow()
        operation_state = self.appliance.status.get(
            StatusKey.BSH_COMMON_OPERATION_STATE
        )
        if (
            operation_state is not None
            and operation_state.value == BSH_OPERATION_STATE_DELAYED_START
            and (start := events.get(EventKey.BSH_COMMON_OPTION_START_IN_RELATIVE))
            and isinstance(start.value, (int, float))
        ):
            if self._start is None or self._start[0] is not start:
                self._start = (start, now + timedelta(seconds=start.value))
        else:
            self._start = None
        remaining = events.get(EventKey.BSH_COMMON_OPTION_REMAINING_PROGRAM_TIME)
        if remaining is None or not isinstance(remaining.value, (int, float)):
            self._finish = None
            self._attr_native_value = None
            return
        if self._start is not None:
            self._finish = None
            # The remaining program time is the duration of the whole program
            self._attr_native_value = self._start[1] + timedelta(
                seconds=remaining.value
            )
            return
        if self._finish is None or self._finish[0] is not remaining:
            self._finish = (remaining, now + timedelta(seconds=remaining.value))
        self._attr_native_value = self._finish[1]


class HomeConnectEventSensor(HomeConnectSensor):
    """Sensor class for Home Connect events."""

    _attr_entity_registry_enabled_default = False

    @override
    def update_native_value(self) -> None:
        """Update the sensor's status."""
        event = self.appliance.events.get(cast(EventKey, self.bsh_key))
        if event:
            self._update_native_value(event.value)
        elif self._attr_native_value is None:
            self._attr_native_value = self.entity_description.default_value
