"""Support for Dutch Smart Meter (also known as Smartmeter or P1 port)."""

import asyncio
from asyncio import CancelledError
from collections.abc import Generator
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import IntEnum
from functools import partial
from typing import override
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from dsmr_parser.clients.protocol import create_dsmr_reader
from dsmr_parser.clients.rfxtrx_protocol import (
    create_rfxtrx_dsmr_reader,
    create_rfxtrx_tcp_dsmr_reader,
)
from dsmr_parser.objects import DSMRObject, MbusDevice, Telegram

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    EVENT_HOMEASSISTANT_STOP,
    EntityCategory,
    UnitOfEnergy,
    UnitOfVolume,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_platforms,
)
from homeassistant.helpers.typing import StateType

from . import DsmrConfigEntry
from .const import (
    CONF_DSMR_VERSION,
    CONF_ENCRYPTION_KEY,
    CONF_SERIAL_ID,
    CONF_SERIAL_ID_GAS,
    DEFAULT_PRECISION,
    DEFAULT_RECONNECT_INTERVAL,
    DEVICE_NAME_ELECTRICITY,
    DEVICE_NAME_GAS,
    DEVICE_NAME_HEAT,
    DEVICE_NAME_WATER,
    DOMAIN,
    DSMR_PROTOCOL,
    LOGGER,
    RFXTRX_DSMR_PROTOCOL,
)

EVENT_TELEGRAM = "dsmr_telegram_{}"

UNIT_CONVERSION = {"m3": UnitOfVolume.CUBIC_METERS}


def get_eso_profile(telegram: Telegram) -> str | None:
    """Return the decoded ESO profile name from the 96.13.0 text message."""
    if (profile_object := getattr(telegram, "TEXT_MESSAGE", None)) is None:
        return None

    value = profile_object.value
    if not isinstance(value, str):
        return None

    try:
        profile = bytes.fromhex(value).decode("ascii")
    except ValueError:
        return None

    return profile or None


@dataclass(frozen=True, kw_only=True)
class DSMRSensorEntityDescription(SensorEntityDescription):
    """Represents an DSMR Sensor."""

    dsmr_versions: set[str] | None = None
    is_gas: bool = False
    is_water: bool = False
    is_heat: bool = False
    is_event_counter: bool = False
    obis_reference: str


class MbusDeviceType(IntEnum):
    """Types of mbus devices (13757-3:2013)."""

    GAS = 3
    HEAT = 4
    WATER = 7
    HEAT_COOL = 12


SENSORS: tuple[DSMRSensorEntityDescription, ...] = (
    DSMRSensorEntityDescription(
        key="timestamp",
        obis_reference="P1_MESSAGE_TIMESTAMP",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="current_electricity_usage",
        translation_key="current_electricity_usage",
        obis_reference="CURRENT_ELECTRICITY_USAGE",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="current_electricity_delivery",
        translation_key="current_electricity_delivery",
        obis_reference="CURRENT_ELECTRICITY_DELIVERY",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="electricity_active_tariff",
        translation_key="electricity_active_tariff",
        obis_reference="ELECTRICITY_ACTIVE_TARIFF",
        dsmr_versions={
            "2.2",
            "4",
            "5",
            "5B",
            "5L",
            "5EONHU",
            "MSn",
            "SAGEMCOM_T210_D_R",
            "5SWISS",
            "ISKRA_IE",
        },
        device_class=SensorDeviceClass.ENUM,
        options=["low", "normal"],
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_1",
        translation_key="electricity_used_tariff_1",
        obis_reference="ELECTRICITY_USED_TARIFF_1",
        dsmr_versions={
            "2.2",
            "4",
            "5",
            "5B",
            "5L",
            "5EONHU",
            "5ESOLT",
            "MSn",
            "SAGEMCOM_T210_D_R",
            "5SWISS",
            "ISKRA_IE",
        },
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_2",
        translation_key="electricity_used_tariff_2",
        obis_reference="ELECTRICITY_USED_TARIFF_2",
        dsmr_versions={
            "2.2",
            "4",
            "5",
            "5B",
            "5L",
            "5EONHU",
            "5ESOLT",
            "MSn",
            "SAGEMCOM_T210_D_R",
            "5SWISS",
            "ISKRA_IE",
        },
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_3",
        translation_key="electricity_used_tariff_3",
        obis_reference="ELECTRICITY_USED_TARIFF_3",
        dsmr_versions={"5EONHU", "5ESOLT"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_used_tariff_4",
        translation_key="electricity_used_tariff_4",
        obis_reference="ELECTRICITY_USED_TARIFF_4",
        dsmr_versions={"5EONHU", "5ESOLT"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_1",
        translation_key="electricity_delivered_tariff_1",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_1",
        dsmr_versions={
            "2.2",
            "4",
            "5",
            "5B",
            "5L",
            "5EONHU",
            "5ESOLT",
            "MSn",
            "SAGEMCOM_T210_D_R",
            "5SWISS",
            "ISKRA_IE",
        },
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_2",
        translation_key="electricity_delivered_tariff_2",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_2",
        dsmr_versions={
            "2.2",
            "4",
            "5",
            "5B",
            "5L",
            "5EONHU",
            "5ESOLT",
            "MSn",
            "SAGEMCOM_T210_D_R",
            "5SWISS",
            "ISKRA_IE",
        },
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_3",
        translation_key="electricity_delivered_tariff_3",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_3",
        dsmr_versions={"5EONHU", "5ESOLT"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_delivered_tariff_4",
        translation_key="electricity_delivered_tariff_4",
        obis_reference="ELECTRICITY_DELIVERED_TARIFF_4",
        dsmr_versions={"5EONHU", "5ESOLT"},
        force_update=True,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l1_positive",
        translation_key="instantaneous_active_power_l1_positive",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L1_POSITIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l2_positive",
        translation_key="instantaneous_active_power_l2_positive",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L2_POSITIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l3_positive",
        translation_key="instantaneous_active_power_l3_positive",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L3_POSITIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l1_negative",
        translation_key="instantaneous_active_power_l1_negative",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L1_NEGATIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l2_negative",
        translation_key="instantaneous_active_power_l2_negative",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L2_NEGATIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_active_power_l3_negative",
        translation_key="instantaneous_active_power_l3_negative",
        obis_reference="INSTANTANEOUS_ACTIVE_POWER_L3_NEGATIVE",
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="short_power_failure_count",
        translation_key="short_power_failure_count",
        obis_reference="SHORT_POWER_FAILURE_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="long_power_failure_count",
        translation_key="long_power_failure_count",
        obis_reference="LONG_POWER_FAILURE_COUNT",
        dsmr_versions={"2.2", "4", "5", "5L", "MSn", "5SWISS"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_sag_l1_count",
        translation_key="voltage_sag_l1_count",
        obis_reference="VOLTAGE_SAG_L1_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_sag_l2_count",
        translation_key="voltage_sag_l2_count",
        obis_reference="VOLTAGE_SAG_L2_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_sag_l3_count",
        translation_key="voltage_sag_l3_count",
        obis_reference="VOLTAGE_SAG_L3_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_swell_l1_count",
        translation_key="voltage_swell_l1_count",
        obis_reference="VOLTAGE_SWELL_L1_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_swell_l2_count",
        translation_key="voltage_swell_l2_count",
        obis_reference="VOLTAGE_SWELL_L2_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="voltage_swell_l3_count",
        translation_key="voltage_swell_l3_count",
        obis_reference="VOLTAGE_SWELL_L3_COUNT",
        dsmr_versions={"2.2", "4", "5", "5ESOLT", "5L", "5SWISS", "MSn"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.TOTAL_INCREASING,
        is_event_counter=True,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_voltage_l1",
        translation_key="instantaneous_voltage_l1",
        obis_reference="INSTANTANEOUS_VOLTAGE_L1",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_voltage_l2",
        translation_key="instantaneous_voltage_l2",
        obis_reference="INSTANTANEOUS_VOLTAGE_L2",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_voltage_l3",
        translation_key="instantaneous_voltage_l3",
        obis_reference="INSTANTANEOUS_VOLTAGE_L3",
        device_class=SensorDeviceClass.VOLTAGE,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_l1",
        translation_key="instantaneous_current_l1",
        obis_reference="INSTANTANEOUS_CURRENT_L1",
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_l2",
        translation_key="instantaneous_current_l2",
        obis_reference="INSTANTANEOUS_CURRENT_L2",
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_l3",
        translation_key="instantaneous_current_l3",
        obis_reference="INSTANTANEOUS_CURRENT_L3",
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="belgium_max_power_per_phase",
        translation_key="max_power_per_phase",
        obis_reference="ACTUAL_TRESHOLD_ELECTRICITY",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="belgium_max_current_per_phase",
        translation_key="max_current_per_phase",
        obis_reference="FUSE_THRESHOLD_L1",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="electricity_imported_total",
        translation_key="electricity_imported_total",
        obis_reference="ELECTRICITY_IMPORTED_TOTAL",
        dsmr_versions={
            "5L",
            "5S",
            "Q3D",
            "5EONHU",
            "5ESOLT",
            "MSn",
            "SAGEMCOM_T210_D_R",
            "5SWISS",
        },
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="electricity_exported_total",
        translation_key="electricity_exported_total",
        obis_reference="ELECTRICITY_EXPORTED_TOTAL",
        dsmr_versions={
            "5L",
            "5S",
            "Q3D",
            "5EONHU",
            "5ESOLT",
            "MSn",
            "SAGEMCOM_T210_D_R",
        },
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="belgium_version_information",
        translation_key="belgium_version_information",
        obis_reference="BELGIUM_VERSION_INFORMATION",
        dsmr_versions={"5B"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="belgium_equipment_identifier",
        translation_key="belgium_equipment_identifier",
        obis_reference="BELGIUM_EQUIPMENT_IDENTIFIER",
        dsmr_versions={"5B"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="belgium_switch_position",
        translation_key="belgium_switch_position",
        obis_reference="ACTUAL_SWITCH_POSITION",
        dsmr_versions={"5B"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="belgium_text_message",
        translation_key="belgium_text_message",
        obis_reference="TEXT_MESSAGE",
        dsmr_versions={"5B"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="belgium_maximum_demand_history",
        translation_key="belgium_maximum_demand_history",
        obis_reference="BELGIUM_MAXIMUM_DEMAND_13_MONTHS",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="belgium_current_average_demand",
        translation_key="current_average_demand",
        obis_reference="BELGIUM_CURRENT_AVERAGE_DEMAND",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="belgium_maximum_demand_current_month",
        translation_key="maximum_demand_current_month",
        obis_reference="BELGIUM_MAXIMUM_DEMAND_MONTH",
        dsmr_versions={"5B"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DSMRSensorEntityDescription(
        key="hourly_gas_meter_reading",
        translation_key="gas_meter_reading",
        obis_reference="HOURLY_GAS_METER_READING",
        dsmr_versions={"4", "5", "5L", "MSn"},
        is_gas=True,
        device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="gas_meter_reading",
        translation_key="gas_meter_reading",
        obis_reference="GAS_METER_READING",
        dsmr_versions={"2.2"},
        is_gas=True,
        device_class=SensorDeviceClass.GAS,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    DSMRSensorEntityDescription(
        key="actual_threshold_electricity",
        translation_key="actual_threshold_electricity",
        obis_reference="ACTUAL_TRESHOLD_ELECTRICITY",  # Misspelled in external tool
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_electricity_combined",
        translation_key="electricity_combined",
        obis_reference="EON_HU_ELECTRICITY_COMBINED",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_total",
        translation_key="instantaneous_power_factor_total",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_TOTAL",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_l1",
        translation_key="instantaneous_power_factor_l1",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_L1",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_l2",
        translation_key="instantaneous_power_factor_l2",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_L2",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_instantaneous_power_factor_l3",
        translation_key="instantaneous_power_factor_l3",
        obis_reference="EON_HU_INSTANTANEOUS_POWER_FACTOR_L3",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="eon_hu_frequency",
        obis_reference="EON_HU_FREQUENCY",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="fuse_threshold_l1",
        translation_key="fuse_threshold_l1",
        obis_reference="FUSE_THRESHOLD_L1",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="fuse_threshold_l2",
        translation_key="fuse_threshold_l2",
        obis_reference="FUSE_THRESHOLD_L2",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="fuse_threshold_l3",
        translation_key="fuse_threshold_l3",
        obis_reference="FUSE_THRESHOLD_L3",
        dsmr_versions={"5EONHU"},
        device_class=SensorDeviceClass.CURRENT,
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="text_message",
        translation_key="text_message",
        obis_reference="TEXT_MESSAGE",
        dsmr_versions={"5EONHU"},
        entity_registry_enabled_default=False,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_imported_total",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_imported_total",
        obis_reference="ELECTRICITY_REACTIVE_IMPORTED_TOTAL",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_imported_tariff_1",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_imported_tariff_1",
        obis_reference="ELECTRICITY_REACTIVE_IMPORTED_TARIFF_1",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_imported_tariff_2",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_imported_tariff_2",
        obis_reference="ELECTRICITY_REACTIVE_IMPORTED_TARIFF_2",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_imported_tariff_3",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_imported_tariff_3",
        obis_reference="ELECTRICITY_REACTIVE_IMPORTED_TARIFF_3",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_imported_tariff_4",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_imported_tariff_4",
        obis_reference="ELECTRICITY_REACTIVE_IMPORTED_TARIFF_4",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_exported_total",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_exported_total",
        obis_reference="ELECTRICITY_REACTIVE_EXPORTED_TOTAL",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_exported_tariff_1",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_exported_tariff_1",
        obis_reference="ELECTRICITY_REACTIVE_EXPORTED_TARIFF_1",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_exported_tariff_2",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_exported_tariff_2",
        obis_reference="ELECTRICITY_REACTIVE_EXPORTED_TARIFF_2",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_exported_tariff_3",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_exported_tariff_3",
        obis_reference="ELECTRICITY_REACTIVE_EXPORTED_TARIFF_3",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="electricity_reactive_exported_tariff_4",
        device_class=SensorDeviceClass.REACTIVE_ENERGY,
        translation_key="electricity_reactive_exported_tariff_4",
        obis_reference="ELECTRICITY_REACTIVE_EXPORTED_TARIFF_4",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="current_reactive_imported",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="current_reactive_imported",
        obis_reference="CURRENT_REACTIVE_IMPORTED",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="current_reactive_exported",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="current_reactive_exported",
        obis_reference="CURRENT_REACTIVE_EXPORTED",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_reactive_power_l1_positive",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="instantaneous_reactive_power_l1_positive",
        obis_reference="INSTANTANEOUS_REACTIVE_POWER_L1_POSITIVE",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_reactive_power_l2_positive",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="instantaneous_reactive_power_l2_positive",
        obis_reference="INSTANTANEOUS_REACTIVE_POWER_L2_POSITIVE",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_reactive_power_l3_positive",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="instantaneous_reactive_power_l3_positive",
        obis_reference="INSTANTANEOUS_REACTIVE_POWER_L3_POSITIVE",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_reactive_power_l1_negative",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="instantaneous_reactive_power_l1_negative",
        obis_reference="INSTANTANEOUS_REACTIVE_POWER_L1_NEGATIVE",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_reactive_power_l2_negative",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="instantaneous_reactive_power_l2_negative",
        obis_reference="INSTANTANEOUS_REACTIVE_POWER_L2_NEGATIVE",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_reactive_power_l3_negative",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="instantaneous_reactive_power_l3_negative",
        obis_reference="INSTANTANEOUS_REACTIVE_POWER_L3_NEGATIVE",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="average_voltage_l1",
        translation_key="average_voltage_l1",
        obis_reference="ESO_LT_AVERAGE_VOLTAGE_L1",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="average_voltage_l2",
        translation_key="average_voltage_l2",
        obis_reference="ESO_LT_AVERAGE_VOLTAGE_L2",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="average_voltage_l3",
        translation_key="average_voltage_l3",
        obis_reference="ESO_LT_AVERAGE_VOLTAGE_L3",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="eso_lt_instantaneous_voltage",
        translation_key="eso_lt_instantaneous_voltage",
        obis_reference="ESO_LT_INSTANTANEOUS_VOLTAGE",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="eso_lt_instantaneous_current",
        translation_key="eso_lt_instantaneous_current",
        obis_reference="ESO_LT_INSTANTANEOUS_CURRENT",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_in_neutral",
        translation_key="instantaneous_current_in_neutral",
        obis_reference="ESO_LT_INSTANTANEOUS_CURRENT_IN_NEUTRAL",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_current_sum_over_all_phases",
        translation_key="instantaneous_current_sum_over_all_phases",
        obis_reference="ESO_LT_INSTANTANEOUS_CURRENT_SUM_OVER_ALL_PHASES",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="eso_lt_frequency",
        translation_key="eso_lt_frequency",
        obis_reference="ESO_LT_FREQUENCY",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="eso_lt_instantaneous_active_power",
        translation_key="eso_lt_instantaneous_active_power",
        obis_reference="ESO_LT_INSTANTANEOUS_ACTIVE_POWER",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_import_power",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_import_power",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_IMPORT_POWER",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_import_power_l1",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_import_power_l1",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_IMPORT_POWER_L1",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_import_power_l2",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_import_power_l2",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_IMPORT_POWER_L2",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_import_power_l3",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_import_power_l3",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_IMPORT_POWER_L3",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_export_power",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_export_power",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_EXPORT_POWER",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_export_power_l1",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_export_power_l1",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_EXPORT_POWER_L1",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_export_power_l2",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_export_power_l2",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_EXPORT_POWER_L2",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_apparent_export_power_l3",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="instantaneous_apparent_export_power_l3",
        obis_reference="ESO_LT_INSTANTANEOUS_APPARENT_EXPORT_POWER_L3",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="average_import_power",
        translation_key="average_import_power",
        obis_reference="ESO_LT_AVERAGE_IMPORT_POWER",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="average_net_power",
        translation_key="average_net_power",
        obis_reference="ESO_LT_AVERAGE_NET_POWER",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="average_total_power",
        translation_key="average_total_power",
        obis_reference="ESO_LT_AVERAGE_TOTAL_POWER",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_power_factor_total",
        translation_key="instantaneous_power_factor_total",
        obis_reference="ESO_LT_INSTANTANEOUS_POWER_FACTOR_TOTAL",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_power_factor_l1",
        translation_key="instantaneous_power_factor_l1",
        obis_reference="ESO_LT_INSTANTANEOUS_POWER_FACTOR_L1",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_power_factor_l2",
        translation_key="instantaneous_power_factor_l2",
        obis_reference="ESO_LT_INSTANTANEOUS_POWER_FACTOR_L2",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="instantaneous_power_factor_l3",
        translation_key="instantaneous_power_factor_l3",
        obis_reference="ESO_LT_INSTANTANEOUS_POWER_FACTOR_L3",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="minimum_power_factor",
        translation_key="minimum_power_factor",
        obis_reference="ESO_LT_MINIMUM_POWER_FACTOR",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="measurement_period",
        translation_key="measurement_period",
        obis_reference="ESO_LT_MEASUREMENT_PERIOD_3_FOR_INSTANTANEOUS_VALUES",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="demand_register_active_energy_import",
        translation_key="demand_register_active_energy_import",
        obis_reference="ESO_LT_DEMAND_REGISTER_1_ACTIVE_ENERGY_IMPORT",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="demand_register_active_energy_export",
        translation_key="demand_register_active_energy_export",
        obis_reference="ESO_LT_DEMAND_REGISTER_2_ACTIVE_ENERGY_EXPORT",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="demand_register_reactive_energy_import",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="demand_register_reactive_energy_import",
        obis_reference="ESO_LT_DEMAND_REGISTER_3_REACTIVE_ENERGY_IMPORT",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="demand_register_reactive_energy_export",
        device_class=SensorDeviceClass.REACTIVE_POWER,
        translation_key="demand_register_reactive_energy_export",
        obis_reference="ESO_LT_DEMAND_REGISTER_4_REACTIVE_ENERGY_EXPORT",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="demand_register_apparent_energy_import",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="demand_register_apparent_energy_import",
        obis_reference="ESO_LT_DEMAND_REGISTER_5_APPARENT_ENERGY_IMPORT",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="demand_register_apparent_energy_export",
        device_class=SensorDeviceClass.APPARENT_POWER,
        translation_key="demand_register_apparent_energy_export",
        obis_reference="ESO_LT_DEMAND_REGISTER_6_APPARENT_ENERGY_EXPORT",
        dsmr_versions={"5ESOLT"},
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="duration_of_last_voltage_sag_l1",
        translation_key="duration_of_last_voltage_sag_l1",
        obis_reference="ESO_LT_DURATION_OF_LAST_VOLTAGE_SAG_L1",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="duration_of_last_voltage_sag_l2",
        translation_key="duration_of_last_voltage_sag_l2",
        obis_reference="ESO_LT_DURATION_OF_LAST_VOLTAGE_SAG_L2",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="duration_of_last_voltage_sag_l3",
        translation_key="duration_of_last_voltage_sag_l3",
        obis_reference="ESO_LT_DURATION_OF_LAST_VOLTAGE_SAG_L3",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="magnitude_of_last_voltage_sag_l1",
        translation_key="magnitude_of_last_voltage_sag_l1",
        obis_reference="ESO_LT_MAGNITUDE_OF_LAST_VOLTAGE_SAG_L1",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="magnitude_of_last_voltage_sag_l2",
        translation_key="magnitude_of_last_voltage_sag_l2",
        obis_reference="ESO_LT_MAGNITUDE_OF_LAST_VOLTAGE_SAG_L2",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="magnitude_of_last_voltage_sag_l3",
        translation_key="magnitude_of_last_voltage_sag_l3",
        obis_reference="ESO_LT_MAGNITUDE_OF_LAST_VOLTAGE_SAG_L3",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="duration_of_last_voltage_swell_l1",
        translation_key="duration_of_last_voltage_swell_l1",
        obis_reference="ESO_LT_DURATION_OF_LAST_VOLTAGE_SWELL_L1",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="duration_of_last_voltage_swell_l2",
        translation_key="duration_of_last_voltage_swell_l2",
        obis_reference="ESO_LT_DURATION_OF_LAST_VOLTAGE_SWELL_L2",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="duration_of_last_voltage_swell_l3",
        translation_key="duration_of_last_voltage_swell_l3",
        obis_reference="ESO_LT_DURATION_OF_LAST_VOLTAGE_SWELL_L3",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="magnitude_of_last_voltage_swell_l1",
        translation_key="magnitude_of_last_voltage_swell_l1",
        obis_reference="ESO_LT_MAGNITUDE_OF_LAST_VOLTAGE_SWELL_L1",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="magnitude_of_last_voltage_swell_l2",
        translation_key="magnitude_of_last_voltage_swell_l2",
        obis_reference="ESO_LT_MAGNITUDE_OF_LAST_VOLTAGE_SWELL_L2",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="magnitude_of_last_voltage_swell_l3",
        translation_key="magnitude_of_last_voltage_swell_l3",
        obis_reference="ESO_LT_MAGNITUDE_OF_LAST_VOLTAGE_SWELL_L3",
        dsmr_versions={"5ESOLT"},
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="active_firmware_identifier",
        translation_key="active_firmware_identifier",
        obis_reference="ESO_LT_ACTIVE_FIRMWARE_IDENTIFIER",
        dsmr_versions={"5ESOLT"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="active_firmware_signature",
        translation_key="active_firmware_signature",
        obis_reference="ESO_LT_ACTIVE_FIRMWARE_SIGNATURE",
        dsmr_versions={"5ESOLT"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="active_firmware_identifier_1",
        translation_key="active_firmware_identifier_1",
        obis_reference="ESO_LT_ACTIVE_FIRMWARE_IDENTIFIER_1",
        dsmr_versions={"5ESOLT"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    DSMRSensorEntityDescription(
        key="active_firmware_signature_1",
        translation_key="active_firmware_signature_1",
        obis_reference="ESO_LT_ACTIVE_FIRMWARE_SIGNATURE_1",
        dsmr_versions={"5ESOLT"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)

SENSORS_MBUS_DEVICE_TYPE: dict[int, tuple[DSMRSensorEntityDescription, ...]] = {
    MbusDeviceType.GAS: (
        DSMRSensorEntityDescription(
            key="belgium_gas_device_type",
            translation_key="belgium_gas_device_type",
            obis_reference="MBUS_DEVICE_TYPE",
            dsmr_versions={"5B"},
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            is_gas=True,
        ),
        DSMRSensorEntityDescription(
            key="belgium_gas_equipment_identifier",
            translation_key="belgium_gas_equipment_identifier",
            obis_reference="MBUS_EQUIPMENT_IDENTIFIER",
            dsmr_versions={"5B"},
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            is_gas=True,
        ),
        DSMRSensorEntityDescription(
            key="belgium_gas_valve_position",
            translation_key="belgium_gas_valve_position",
            obis_reference="MBUS_VALVE_POSITION",
            dsmr_versions={"5B"},
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            is_gas=True,
        ),
        DSMRSensorEntityDescription(
            key="gas_reading",
            translation_key="gas_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_gas=True,
            device_class=SensorDeviceClass.GAS,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
    ),
    MbusDeviceType.HEAT: (
        DSMRSensorEntityDescription(
            key="heat_reading",
            translation_key="heat_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_heat=True,
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
    ),
    MbusDeviceType.WATER: (
        DSMRSensorEntityDescription(
            key="water_reading",
            translation_key="water_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_water=True,
            device_class=SensorDeviceClass.WATER,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
    ),
    MbusDeviceType.HEAT_COOL: (
        DSMRSensorEntityDescription(
            key="heat_reading",
            translation_key="heat_meter_reading",
            obis_reference="MBUS_METER_READING",
            is_heat=True,
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
    ),
}


def device_class_and_uom(
    data: Telegram | MbusDevice,
    entity_description: DSMRSensorEntityDescription,
) -> tuple[SensorDeviceClass | None, str | None]:
    """Get native unit of measurement from telegram,."""
    dsmr_object = getattr(data, entity_description.obis_reference)
    uom: str | None = dsmr_object.unit or None
    with suppress(ValueError):
        if entity_description.device_class == SensorDeviceClass.GAS and (
            enery_uom := UnitOfEnergy(str(uom))
        ):
            return (SensorDeviceClass.ENERGY, enery_uom)
    if uom in UNIT_CONVERSION:
        return (entity_description.device_class, UNIT_CONVERSION[uom])
    return (entity_description.device_class, uom)


def rename_old_gas_to_mbus(
    hass: HomeAssistant, entry: DsmrConfigEntry, mbus_device_id: str
) -> None:
    """Rename old gas sensor to mbus variant."""
    dev_reg = dr.async_get(hass)
    for dev_id in (mbus_device_id, entry.entry_id):
        device_entry_v1 = dev_reg.async_get_device_by_identifier(
            (DOMAIN, dev_id), entry.entry_id
        )
        if device_entry_v1 is not None:
            device_id = device_entry_v1.id

            ent_reg = er.async_get(hass)
            entries = er.async_entries_for_device(ent_reg, device_id)

            for entity in entries:
                if entity.unique_id.endswith(
                    "belgium_5min_gas_meter_reading"
                ) or entity.unique_id.endswith("hourly_gas_meter_reading"):
                    if ent_reg.async_get_entity_id(
                        SENSOR_DOMAIN, DOMAIN, mbus_device_id
                    ):
                        LOGGER.debug(
                            "Skip migration of %s because it already exists",
                            entity.entity_id,
                        )
                        continue
                    new_device = dev_reg.async_get_or_create(
                        config_entry_id=entry.entry_id,
                        identifiers={(DOMAIN, mbus_device_id)},
                    )
                    ent_reg.async_update_entity(
                        entity.entity_id,
                        new_unique_id=mbus_device_id,
                        device_id=new_device.id,
                    )
                    LOGGER.debug(
                        "Migrated entity %s from unique id %s to %s",
                        entity.entity_id,
                        entity.unique_id,
                        mbus_device_id,
                    )
            # Cleanup old device
            dev_entities = er.async_entries_for_device(
                ent_reg, device_id, include_disabled_entities=True
            )
            if not dev_entities:
                dev_reg.async_remove_device(device_id)


def is_supported_description(
    data: Telegram | MbusDevice,
    description: DSMRSensorEntityDescription,
    dsmr_version: str,
) -> bool:
    """Check if this description is present and supported by the meter profile."""
    if not hasattr(data, description.obis_reference):
        return False

    return (
        description.dsmr_versions is None or dsmr_version in description.dsmr_versions
    )


def get_entity_unique_id(
    description: DSMRSensorEntityDescription,
    entry: DsmrConfigEntry,
    serial_id: str = "",
    mbus_id: int = 0,
) -> str:
    """Return the unique ID without constructing an entity."""
    device_serial = entry.data[CONF_SERIAL_ID]
    if description.is_gas:
        device_serial = serial_id or entry.data[CONF_SERIAL_ID_GAS]
    elif description.is_water or description.is_heat:
        device_serial = serial_id or device_serial
    if device_serial is None:
        device_serial = entry.entry_id

    if mbus_id:
        unique_id = device_serial if serial_id else f"{device_serial}_{mbus_id}"
        if description.key.startswith("belgium_gas_"):
            unique_id += f"_{description.key}"
        return unique_id
    return f"{device_serial}_{description.key}"


def create_mbus_entities(
    hass: HomeAssistant,
    telegram: Telegram,
    entry: DsmrConfigEntry,
    dsmr_version: str,
    active_entities: dict[str, DSMREntity],
    migrated_mbus_device_ids: set[str],
) -> Generator[tuple[str, DSMREntity]]:
    """Find MBUS entities, constructing only newly discovered entities."""
    mbus_devices: list[MbusDevice] = getattr(telegram, "MBUS_DEVICES", [])
    for device in mbus_devices:
        if (device_type := getattr(device, "MBUS_DEVICE_TYPE", None)) is None:
            continue
        type_ = int(device_type.value)

        if type_ not in SENSORS_MBUS_DEVICE_TYPE:
            LOGGER.warning("Unsupported MBUS_DEVICE_TYPE (%d)", type_)
            continue

        if identifier := getattr(device, "MBUS_EQUIPMENT_IDENTIFIER", None):
            serial_ = identifier.value
            if serial_ not in migrated_mbus_device_ids:
                rename_old_gas_to_mbus(hass, entry, serial_)
                migrated_mbus_device_ids.add(serial_)
        else:
            serial_ = ""

        for description in SENSORS_MBUS_DEVICE_TYPE.get(type_, ()):
            if not is_supported_description(device, description, dsmr_version):
                continue
            unique_id = get_entity_unique_id(
                description, entry, serial_, device.channel_id
            )
            if (entity := active_entities.get(unique_id)) is not None:
                yield unique_id, entity
                continue
            yield (
                unique_id,
                DSMREntity(
                    description,
                    entry,
                    telegram,
                    *device_class_and_uom(device, description),  # type: ignore[arg-type]
                    serial_,
                    device.channel_id,
                ),
            )


def get_dsmr_object(
    telegram: Telegram | None, mbus_id: int, obis_reference: str
) -> DSMRObject | list | None:
    """Extract DSMR object from telegram."""
    if not telegram:
        return None

    telegram_or_device: Telegram | MbusDevice | None = telegram
    if mbus_id:
        telegram_or_device = telegram.get_mbus_device_by_channel(mbus_id)
        if telegram_or_device is None:
            return None

    return getattr(telegram_or_device, obis_reference, None)


@dataclass
class ESOProfileState:
    """Track the last observed ESO profile and provisional entities."""

    last_profile: str | None = None
    checked: bool = False
    provisional_unique_ids: set[str] = field(default_factory=set)
    migrated_mbus_device_ids: set[str] = field(default_factory=set)
    entities_initialized: bool = False


def create_desired_entities(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    telegram: Telegram,
    dsmr_version: str,
    active_entities: dict[str, DSMREntity],
    migrated_mbus_device_ids: set[str],
) -> dict[str, DSMREntity]:
    """Find present entities, constructing only those not already active."""
    desired_entities = dict(
        create_mbus_entities(
            hass,
            telegram,
            entry,
            dsmr_version,
            active_entities,
            migrated_mbus_device_ids,
        )
    )

    for description in SENSORS:
        if not is_supported_description(telegram, description, dsmr_version) or (
            (description.is_gas or description.is_heat)
            and CONF_SERIAL_ID_GAS not in entry.data
        ):
            continue

        unique_id = get_entity_unique_id(description, entry)
        if (entity := active_entities.get(unique_id)) is None:
            entity = (
                DSMRBelgiumDemandHistory(description, entry, telegram)
                if description.key == "belgium_maximum_demand_history"
                else DSMREntity(
                    description,
                    entry,
                    telegram,
                    *device_class_and_uom(telegram, description),  # type: ignore[arg-type]
                )
            )
        desired_entities[unique_id] = entity

    return desired_entities


async def async_remove_obsolete_entities(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    active_entities: dict[str, DSMREntity],
    desired_entities: dict[str, DSMREntity],
    *,
    profile_changed: bool,
    provisional_unique_ids: set[str],
) -> None:
    """Remove obsolete entities after a confirmed profile or provisional check."""
    absent_unique_ids = active_entities.keys() - desired_entities.keys()
    removed_unique_ids = (
        absent_unique_ids
        if profile_changed
        else absent_unique_ids & provisional_unique_ids
    )
    provisional_unique_ids.difference_update(removed_unique_ids)
    if not removed_unique_ids:
        return

    entity_registry = er.async_get(hass)
    platforms = async_get_platforms(hass, DOMAIN)
    for unique_id in removed_unique_ids:
        entity_id = entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, unique_id
        )
        if entity_id is not None:
            for platform in platforms:
                if platform.config_entry is entry and entity_id in platform.entities:
                    await platform.async_remove_entity(entity_id)
                    break
        active_entities.pop(unique_id)


def async_add_new_entities(
    async_add_entities: AddConfigEntryEntitiesCallback,
    active_entities: dict[str, DSMREntity],
    desired_entities: dict[str, DSMREntity],
) -> None:
    """Add entities that are newly present in the current telegram/profile."""
    new_entities = [
        entity
        for unique_id, entity in desired_entities.items()
        if unique_id not in active_entities
    ]
    if new_entities:
        async_add_entities(new_entities)
    active_entities.update(
        {
            unique_id: entity
            for unique_id, entity in desired_entities.items()
            if unique_id not in active_entities
        }
    )


async def async_reconcile_entities(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    active_entities: dict[str, DSMREntity],
    reconcile_lock: asyncio.Lock,
    profile_state: ESOProfileState,
    dsmr_version: str,
) -> None:
    """Reconcile the entity set with fields in the latest telegram."""
    async with reconcile_lock:
        telegram = entry.runtime_data.telegram
        if not telegram:
            return
        if dsmr_version != "5ESOLT" and profile_state.entities_initialized:
            return

        eso_profile = get_eso_profile(telegram) if dsmr_version == "5ESOLT" else None
        profile_changed = False
        profile_confirmed = False
        if dsmr_version == "5ESOLT":
            if eso_profile is None:
                if not profile_state.checked:
                    LOGGER.warning(
                        "ESO meter reported an unknown or missing profile; "
                        "using fields present in the telegram"
                    )
            elif all(
                hasattr(telegram, obis_reference)
                for obis_reference in (
                    "ELECTRICITY_IMPORTED_TOTAL",
                    "ELECTRICITY_EXPORTED_TOTAL",
                )
            ):
                # A profile transition is only trusted when the telegram also
                # contains the mandatory cumulative energy registers.
                profile_changed = eso_profile != profile_state.last_profile
                if profile_state.last_profile is None:
                    LOGGER.debug("Detected initial ESO meter profile: %s", eso_profile)
                elif profile_changed:
                    LOGGER.debug(
                        "Detected ESO meter profile change: %s -> %s",
                        profile_state.last_profile,
                        eso_profile,
                    )
                profile_state.last_profile = eso_profile
                profile_confirmed = True
            profile_state.checked = True

        desired_entities = create_desired_entities(
            hass,
            entry,
            telegram,
            dsmr_version,
            active_entities,
            profile_state.migrated_mbus_device_ids,
        )
        if dsmr_version == "5ESOLT":
            if profile_confirmed:
                await async_remove_obsolete_entities(
                    hass,
                    entry,
                    active_entities,
                    desired_entities,
                    profile_changed=profile_changed,
                    provisional_unique_ids=profile_state.provisional_unique_ids,
                )
                profile_state.provisional_unique_ids.clear()
            else:
                # Keep provisional entities until a complete telegram confirms
                # the profile; partial telegrams may omit previously seen fields.
                profile_state.provisional_unique_ids.update(
                    desired_entities.keys() - active_entities.keys()
                )
        async_add_new_entities(async_add_entities, active_entities, desired_entities)
        if dsmr_version != "5ESOLT":
            profile_state.entities_initialized = True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DsmrConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DSMR sensor."""
    dsmr_version = entry.data[CONF_DSMR_VERSION]
    active_entities: dict[str, DSMREntity] = {}
    reconcile_lock = asyncio.Lock()
    profile_state = ESOProfileState()

    def update_entities_telegram(telegram: Telegram | None) -> None:
        """Update entities with latest telegram and trigger state update."""
        async_dispatcher_send(hass, EVENT_TELEGRAM.format(entry.entry_id), telegram)
        entry.runtime_data.telegram = telegram
        if telegram and (
            dsmr_version == "5ESOLT" or not profile_state.entities_initialized
        ):
            entry.async_create_task(
                hass,
                async_reconcile_entities(
                    hass,
                    entry,
                    async_add_entities,
                    active_entities,
                    reconcile_lock,
                    profile_state,
                    dsmr_version,
                ),
                "dsmr_reconcile_entities",
            )

    # Legacy network entries stored host and port separately; combine them into
    # the single socket://host:port form newer entries already use, in memory
    # only, so the stored entry stays untouched and rolling back to an older
    # Home Assistant version keeps working.
    port = entry.data[CONF_PORT]
    if CONF_HOST in entry.data:
        port = f"socket://{entry.data[CONF_HOST]}:{port}"

    # Creates an asyncio.Protocol factory for reading DSMR telegrams and calls
    # update_entities_telegram to update entities on arrival. A port starting
    # with "/" is a local serial device, which doesn't need a liveness check;
    # anything else is a network connection that can drop silently, so it gets a
    # keep-alive watchdog that closes the connection (triggering a reconnect)
    # when no telegram arrives in time.
    protocol = entry.data.get(CONF_PROTOCOL, DSMR_PROTOCOL)
    if protocol == RFXTRX_DSMR_PROTOCOL:
        if port.startswith("/"):
            reader_factory = partial(
                create_rfxtrx_dsmr_reader,
                port,
                dsmr_version,
                update_entities_telegram,
                loop=hass.loop,
            )
        else:
            # The RFXtrx serial reader has no keep-alive support, so the network
            # host and port are fed to the dedicated TCP reader instead.
            address = urlparse(port)
            reader_factory = partial(
                create_rfxtrx_tcp_dsmr_reader,
                address.hostname,
                address.port,
                dsmr_version,
                update_entities_telegram,
                loop=hass.loop,
                keep_alive_interval=60,
            )
    else:
        # create_dsmr_reader opens both local devices and any URL (socket://,
        # esphome://, ...); the only difference is the keep-alive watchdog.
        keep_alive = {} if port.startswith("/") else {"keep_alive_interval": 60}
        # authentication_key=None decrypts without verifying the GCM
        # authentication tag; an empty encryption key leaves plain telegrams
        # untouched.
        reader_factory = partial(
            create_dsmr_reader,
            port,
            dsmr_version,
            update_entities_telegram,
            loop=hass.loop,
            encryption_key=entry.data.get(CONF_ENCRYPTION_KEY, ""),
            authentication_key=None,
            **keep_alive,
        )

    async def connect_and_reconnect() -> None:
        """Connect to DSMR and keep reconnecting until Home Assistant stops."""
        stop_listener = None
        transport = None
        protocol = None

        while hass.state is CoreState.not_running or hass.is_running:
            # Start DSMR asyncio.Protocol reader

            # Reflect connected state in devices state by setting an
            # empty telegram resulting in `unknown` states
            update_entities_telegram({})

            try:
                transport, protocol = await reader_factory()

                if transport:
                    # Register listener to close transport on HA shutdown
                    @callback
                    def close_transport(_event: Event) -> None:
                        """Close the transport on HA shutdown."""
                        if not transport:  # noqa: B023
                            return
                        transport.close()  # noqa: B023

                    stop_listener = hass.bus.async_listen_once(
                        EVENT_HOMEASSISTANT_STOP, close_transport
                    )

                    # Wait for reader to close
                    await protocol.wait_closed()

                    # Unexpected disconnect
                    if hass.state is CoreState.not_running or hass.is_running:
                        stop_listener()

                transport = None
                protocol = None

                # Reflect disconnect state in devices state by setting an
                # None telegram resulting in `unavailable` states
                update_entities_telegram(None)

                # throttle reconnect attempts
                await asyncio.sleep(DEFAULT_RECONNECT_INTERVAL)

            except OSError:
                # Log any error while establishing connection and drop to retry
                # connection wait
                LOGGER.exception("Error connecting to DSMR")
                transport = None
                protocol = None

                # Reflect disconnect state in devices state by setting an
                # None telegram resulting in `unavailable` states
                update_entities_telegram(None)

                # throttle reconnect attempts
                await asyncio.sleep(DEFAULT_RECONNECT_INTERVAL)
            except CancelledError:
                # Reflect disconnect state in devices state by setting an
                # None telegram resulting in `unavailable` states
                update_entities_telegram(None)

                if stop_listener and (
                    hass.state is CoreState.not_running or hass.is_running
                ):
                    stop_listener()

                if transport:
                    transport.close()

                if protocol:
                    await protocol.wait_closed()

                return

    # Can't be hass.async_add_job because job runs forever
    task = asyncio.create_task(connect_and_reconnect())

    @callback
    def _async_stop(_: Event) -> None:
        task.cancel()

    # Make sure task is cancelled on shutdown (or tests complete)
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )

    # Save the task to be able to cancel it when unloading
    entry.runtime_data.task = task


class DSMREntity(SensorEntity):
    """Entity reading values from DSMR telegram."""

    entity_description: DSMRSensorEntityDescription
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        entity_description: DSMRSensorEntityDescription,
        entry: DsmrConfigEntry,
        telegram: Telegram,
        device_class: SensorDeviceClass,
        native_unit_of_measurement: str | None,
        serial_id: str = "",
        mbus_id: int = 0,
    ) -> None:
        """Initialize entity."""
        self.entity_description = entity_description
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = native_unit_of_measurement
        self._entry = entry
        self.telegram: Telegram | None = telegram

        device_serial = entry.data[CONF_SERIAL_ID]
        device_name = DEVICE_NAME_ELECTRICITY
        if entity_description.is_gas:
            if serial_id:
                device_serial = serial_id
            else:
                device_serial = entry.data[CONF_SERIAL_ID_GAS]
            device_name = DEVICE_NAME_GAS
        if entity_description.is_water:
            if serial_id:
                device_serial = serial_id
            device_name = DEVICE_NAME_WATER
        if entity_description.is_heat:
            if serial_id:
                device_serial = serial_id
            device_name = DEVICE_NAME_HEAT
        if device_serial is None:
            device_serial = entry.entry_id

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_serial)},
            name=device_name,
        )
        self._mbus_id = mbus_id
        self._attr_unique_id = get_entity_unique_id(
            entity_description, entry, serial_id, mbus_id
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to new telegrams."""
        await super().async_added_to_hass()
        # Telegrams received since the entity was created were not delivered
        self.telegram = self._entry.runtime_data.telegram
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, EVENT_TELEGRAM.format(self._entry.entry_id), self.update_data
            )
        )

    @callback
    def update_data(self, telegram: Telegram | None) -> None:
        """Update data."""
        self.telegram = telegram
        if (
            telegram is None
            or get_dsmr_object(
                telegram, self._mbus_id, self.entity_description.obis_reference
            )
            is not None
        ):
            self.async_write_ha_state()

    def get_dsmr_object_attr(self, attribute: str) -> str | None:
        """Read attribute from last received telegram for this DSMR object."""
        # Get the object
        dsmr_object = get_dsmr_object(
            self.telegram, self._mbus_id, self.entity_description.obis_reference
        )
        if dsmr_object is None:
            return None

        # Get the attribute value if the object has it
        attr: str | None = getattr(dsmr_object, attribute)
        return attr

    @property
    @override
    def available(self) -> bool:
        """Entity is only available if there is a telegram."""
        return self.telegram is not None

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of sensor, if available, translate if needed."""
        value: StateType
        if (value := self.get_dsmr_object_attr("value")) is None:
            return None

        if self.entity_description.obis_reference == "ELECTRICITY_ACTIVE_TARIFF":
            return self.translate_tariff(value, self._entry.data[CONF_DSMR_VERSION])

        if self.entity_description.key in {
            "belgium_version_information",
            "belgium_equipment_identifier",
            "belgium_gas_equipment_identifier",
            "active_firmware_identifier",
            "active_firmware_signature",
            "active_firmware_identifier_1",
            "active_firmware_signature_1",
        }:
            return str(value)

        if self.entity_description.key == "belgium_text_message":
            return str(value)[:255]

        with suppress(TypeError, ValueError):
            value = round(float(value), DEFAULT_PRECISION)

        # A zero meter reading is invalid, but event counters can be zero
        if (
            not value
            and self.state_class == SensorStateClass.TOTAL_INCREASING
            and not self.entity_description.is_event_counter
        ):
            return None

        return value

    @property
    @override
    def extra_state_attributes(
        self,
    ) -> dict[str, str | list[dict[str, str | float | None]]] | None:
        """Keep long Belgian utility messages without oversized states."""
        if self.entity_description.key != "belgium_text_message":
            return None
        message = self.get_dsmr_object_attr("value")
        if message is not None and len(str(message)) > 255:
            return {"full_message": str(message)}
        return None

    @staticmethod
    def translate_tariff(value: str, dsmr_version: str) -> str | None:
        """Convert 2/1 to normal/low depending on DSMR version."""
        # DSMR V5B: Note: In Belgium values are swapped:
        # DSMR V5EONHU: Note: In EON HUngary values are swapped:
        # Rate code 2 is used for low rate and rate code 1 is used for normal rate.
        if dsmr_version in ("5B", "5EONHU"):
            if value == "0001":
                value = "0002"
            elif value == "0002":
                value = "0001"
        # DSMR V2.2: Note: Rate code 1 is used for low rate and rate code 2 is
        # used for normal rate.
        if value == "0002":
            return "normal"
        if value == "0001":
            return "low"

        return None


class DSMRBelgiumDemandHistory(DSMREntity):
    """Expose the latest completed Belgian monthly demand and its peak history."""

    def __init__(
        self,
        entity_description: DSMRSensorEntityDescription,
        entry: DsmrConfigEntry,
        telegram: Telegram,
    ) -> None:
        """Initialize historical maximum demand sensor."""
        super().__init__(
            entity_description, entry, telegram, SensorDeviceClass.POWER, "kW"
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the last valid monthly peak."""
        peaks = get_dsmr_object(
            self.telegram, 0, self.entity_description.obis_reference
        )
        if not isinstance(peaks, list):
            return None
        valid = [peak for peak in peaks if self._valid_peak(peak)]
        return (
            float(max(valid, key=lambda peak: peak.datetime).value) if valid else None
        )

    @staticmethod
    def _valid_peak(peak: object) -> bool:
        """Ignore placeholder records with invalid month timestamps."""
        month = getattr(peak, "datetime", None)
        return (
            isinstance(month, datetime)
            and 2000 <= month.year <= 2100
            and isinstance(getattr(peak, "occurred", None), datetime)
            and getattr(peak, "value", None) is not None
        )

    @property
    @override
    def extra_state_attributes(
        self,
    ) -> dict[str, str | list[dict[str, str | float | None]]] | None:
        """Expose all valid demand peaks and their occurrence times."""
        peaks = get_dsmr_object(
            self.telegram, 0, self.entity_description.obis_reference
        )
        if not isinstance(peaks, list):
            return {"monthly_peaks": []}
        return {
            "monthly_peaks": [
                {
                    "month": (
                        peak.datetime.astimezone(ZoneInfo("Europe/Brussels")).date()
                        - timedelta(days=1)
                    ).strftime("%Y-%m"),
                    "peak": float(peak.value),
                    "occurred": (
                        peak.occurred.isoformat()
                        if isinstance(peak.occurred, datetime)
                        else None
                    ),
                }
                for peak in peaks
                if self._valid_peak(peak)
            ]
        }
