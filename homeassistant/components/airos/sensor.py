"""AirOS Sensor component for Home Assistant."""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import override

from airos.airos8 import AirOS8Data
from airos.data import (
    AirOSDataBaseClass,
    DerivedWirelessMode,
    DerivedWirelessRole,
    GBEBand,
    GigaBeamData,
    NetRole,
    WaveData,
)
from airos.gigabeam import is_gigabeam
from airos.wave import WAVE_FAMILY

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfDataRate,
    UnitOfFrequency,
    UnitOfLength,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .coordinator import AirOSConfigEntry, AirOSDataUpdateCoordinator
from .entity import AirOSEntity

_LOGGER = logging.getLogger(__name__)

NETROLE_OPTIONS = [mode.value for mode in NetRole]
WIRELESS_MODE_OPTIONS = [mode.value for mode in DerivedWirelessMode]
WIRELESS_ROLE_OPTIONS = [mode.value for mode in DerivedWirelessRole]
BAND_OPTIONS = [band.value for band in GBEBand]

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AirOSSensorEntityDescription[AirOSDataModel: AirOSDataBaseClass](
    SensorEntityDescription
):
    """Describe an AirOS sensor."""

    value_fn: Callable[[AirOSDataModel], StateType]


AirOS8SensorEntityDescription = AirOSSensorEntityDescription[AirOS8Data]
GigaBeamSensorEntityDescription = AirOSSensorEntityDescription[GigaBeamData]
DualRadioSensorEntityDescription = AirOSSensorEntityDescription[GigaBeamData | WaveData]
WaveSensorEntityDescription = AirOSSensorEntityDescription[WaveData]


def _ntp_sync_age(data: GigaBeamData) -> int | None:
    """Return seconds between the device clock and its last NTP sync.

    Both are device local time without a timezone, so their difference is
    reliable even when the device timezone differs from Home Assistant.
    """
    if data.ntpclient is None or not data.ntpclient.last_sync:
        return None
    now = dt_util.parse_datetime(data.host.time)
    last_sync = dt_util.parse_datetime(data.ntpclient.last_sync)
    if now is None or last_sync is None:
        return None
    return int((now - last_sync).total_seconds())


COMMON_SENSORS: tuple[AirOSSensorEntityDescription, ...] = (
    AirOSSensorEntityDescription(
        key="host_cpuload",
        translation_key="host_cpuload",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.host.cpuload,
        entity_registry_enabled_default=False,
    ),
    AirOSSensorEntityDescription(
        key="host_netrole",
        translation_key="host_netrole",
        device_class=SensorDeviceClass.ENUM,
        value_fn=lambda data: role.value if (role := data.host.netrole) else None,
        options=NETROLE_OPTIONS,
    ),
    AirOSSensorEntityDescription(
        key="wireless_frequency",
        translation_key="wireless_frequency",
        native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.frequency,
    ),
    AirOSSensorEntityDescription(
        key="wireless_essid",
        translation_key="wireless_essid",
        value_fn=lambda data: data.wireless.essid,
    ),
    AirOSSensorEntityDescription(
        key="host_uptime",
        translation_key="host_uptime",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfTime.DAYS,
        value_fn=lambda data: data.host.uptime,
        entity_registry_enabled_default=False,
    ),
    AirOSSensorEntityDescription(
        key="wireless_distance",
        translation_key="wireless_distance",
        native_unit_of_measurement=UnitOfLength.METERS,
        device_class=SensorDeviceClass.DISTANCE,
        suggested_display_precision=1,
        suggested_unit_of_measurement=UnitOfLength.KILOMETERS,
        value_fn=lambda data: data.wireless.distance,
    ),
    AirOSSensorEntityDescription(
        key="wireless_mode",
        translation_key="wireless_mode",
        device_class=SensorDeviceClass.ENUM,
        value_fn=lambda data: data.derived.mode.value,
        options=WIRELESS_MODE_OPTIONS,
        entity_registry_enabled_default=False,
    ),
    AirOSSensorEntityDescription(
        key="wireless_role",
        translation_key="wireless_role",
        device_class=SensorDeviceClass.ENUM,
        value_fn=lambda data: data.derived.role.value,
        options=WIRELESS_ROLE_OPTIONS,
        entity_registry_enabled_default=False,
    ),
    AirOSSensorEntityDescription(
        key="wireless_antenna_gain",
        translation_key="wireless_antenna_gain",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.antenna_gain,
    ),
    AirOSSensorEntityDescription(
        key="wireless_polling_dl_capacity",
        translation_key="wireless_polling_dl_capacity",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.polling.dl_capacity,
    ),
    AirOSSensorEntityDescription(
        key="wireless_polling_ul_capacity",
        translation_key="wireless_polling_ul_capacity",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.polling.ul_capacity,
    ),
)

AIROS8_SENSORS: tuple[AirOS8SensorEntityDescription, ...] = (
    AirOS8SensorEntityDescription(
        key="wireless_throughput_tx",
        translation_key="wireless_throughput_tx",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.throughput.tx,
    ),
    AirOS8SensorEntityDescription(
        key="wireless_throughput_rx",
        translation_key="wireless_throughput_rx",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.throughput.rx,
    ),
)


DUAL_RADIO_SENSORS: tuple[DualRadioSensorEntityDescription, ...] = (
    DualRadioSensorEntityDescription(
        key="wireless_active_band",
        translation_key="wireless_active_band",
        device_class=SensorDeviceClass.ENUM,
        options=BAND_OPTIONS,
        value_fn=lambda data: (
            band.value if (band := data.wireless.active_band) else None
        ),
    ),
    DualRadioSensorEntityDescription(
        key="wireless_link_availability",
        translation_key="wireless_link_availability",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: data.wireless.link_availability,
    ),
    # 60 GHz main radio (frequency and capacity are in the common sensors)
    DualRadioSensorEntityDescription(
        key="radio_60ghz_signal",
        translation_key="radio_60ghz_signal",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_60ghz.signal,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_60ghz_uptime",
        translation_key="radio_60ghz_uptime",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.wireless.radio_60ghz.uptime,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_60ghz_connected_time",
        translation_key="radio_60ghz_connected_time",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.wireless.radio_60ghz.connected_time,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_60ghz_availability",
        translation_key="radio_60ghz_availability",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: data.wireless.radio_60ghz.availability,
    ),
    # 5 GHz backup radio
    DualRadioSensorEntityDescription(
        key="radio_5ghz_frequency",
        translation_key="radio_5ghz_frequency",
        native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_5ghz.frequency,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_5ghz_signal",
        translation_key="radio_5ghz_signal",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_5ghz.signal,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_5ghz_dl_capacity",
        translation_key="radio_5ghz_dl_capacity",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.radio_5ghz.dl_capacity,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_5ghz_ul_capacity",
        translation_key="radio_5ghz_ul_capacity",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.radio_5ghz.ul_capacity,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_5ghz_uptime",
        translation_key="radio_5ghz_uptime",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.wireless.radio_5ghz.uptime,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_5ghz_connected_time",
        translation_key="radio_5ghz_connected_time",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda data: data.wireless.radio_5ghz.connected_time,
        entity_registry_enabled_default=False,
    ),
    DualRadioSensorEntityDescription(
        key="radio_5ghz_availability",
        translation_key="radio_5ghz_availability",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: data.wireless.radio_5ghz.availability,
    ),
)


GIGABEAM_SENSORS: tuple[GigaBeamSensorEntityDescription, ...] = (
    GigaBeamSensorEntityDescription(
        key="radio_60ghz_snr",
        translation_key="radio_60ghz_snr",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_60ghz.snr,
        entity_registry_enabled_default=False,
    ),
    GigaBeamSensorEntityDescription(
        key="ntp_sync_age",
        translation_key="ntp_sync_age",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=_ntp_sync_age,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


WAVE_SENSORS: tuple[WaveSensorEntityDescription, ...] = (
    WaveSensorEntityDescription(
        key="wireless_throughput_tx",
        translation_key="wireless_throughput_tx",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.tx_rate,
    ),
    WaveSensorEntityDescription(
        key="wireless_throughput_rx",
        translation_key="wireless_throughput_rx",
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        value_fn=lambda data: data.wireless.rx_rate,
    ),
    WaveSensorEntityDescription(
        key="host_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.host.temperature,
        entity_registry_enabled_default=False,
    ),
    WaveSensorEntityDescription(
        key="radio_60ghz_remote_signal",
        translation_key="radio_60ghz_remote_signal",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_60ghz.remote_signal,
        entity_registry_enabled_default=False,
    ),
    WaveSensorEntityDescription(
        key="radio_60ghz_dl_link_score",
        translation_key="radio_60ghz_dl_link_score",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_60ghz.dl_link_score,
    ),
    WaveSensorEntityDescription(
        key="radio_60ghz_ul_link_score",
        translation_key="radio_60ghz_ul_link_score",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.wireless.radio_60ghz.ul_link_score,
    ),
    WaveSensorEntityDescription(
        key="radio_60ghz_eirp",
        translation_key="radio_60ghz_eirp",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.wireless.radio_60ghz.eirp,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: AirOSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the AirOS sensors from a config entry."""
    coordinator = config_entry.runtime_data.status

    descriptions: list[AirOSSensorEntityDescription] = [*COMMON_SENSORS]

    if coordinator.device_data["family"] == WAVE_FAMILY:
        descriptions.extend(DUAL_RADIO_SENSORS)
        descriptions.extend(WAVE_SENSORS)
    elif is_gigabeam(coordinator.device_data["devmodel"]):
        descriptions.extend(DUAL_RADIO_SENSORS)
        descriptions.extend(GIGABEAM_SENSORS)
    elif coordinator.device_data["fw_major"] == 8:
        descriptions.extend(AIROS8_SENSORS)

    async_add_entities(
        AirOSSensor(coordinator, description) for description in descriptions
    )


class AirOSSensor(AirOSEntity, SensorEntity):
    """Representation of a Sensor."""

    entity_description: AirOSSensorEntityDescription

    def __init__(
        self,
        coordinator: AirOSDataUpdateCoordinator,
        description: AirOSSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)

        self.entity_description = description
        self._attr_unique_id = f"{coordinator.data.derived.mac}_{description.key}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
