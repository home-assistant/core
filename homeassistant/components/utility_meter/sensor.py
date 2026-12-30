"""Utility meter from sensors providing raw data."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException, InvalidOperation
import logging
from typing import Any, Self, override

from cronsim import CronSim

from homeassistant.components.sensor import (
    DEVICE_CLASS_STATE_CLASSES,
    DEVICE_CLASS_UNITS,
    DOMAIN as SENSOR_DOMAIN,
    RestoreSensor,
    SensorDeviceClass,
    SensorExtraStoredData,
    SensorStateClass,
)
from homeassistant.components.sensor.recorder import _suggest_report_issue  # pylint: disable=home-assistant-component-root-import
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_NAME,
    CONF_UNIQUE_ID,
    EVENT_CORE_CONFIG_UPDATE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    async_noop,
    callback,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device import async_entity_id_to_device
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
    async_create_platform_config_not_supported_issue,
)
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_state_change_event,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util, slugify
from homeassistant.util.enum import try_parse_enum

from .const import (
    BIMONTHLY,
    CONF_CRON_PATTERN,
    CONF_METER,
    CONF_METER_DELTA_VALUES,
    CONF_METER_NET_CONSUMPTION,
    CONF_METER_OFFSET,
    CONF_METER_PERIODICALLY_RESETTING,
    CONF_METER_TYPE,
    CONF_SENSOR_ALWAYS_AVAILABLE,
    CONF_SOURCE_SENSOR,
    CONF_TARIFF,
    CONF_TARIFF_ENTITY,
    CONF_TARIFFS,
    DAILY,
    DATA_TARIFF_SENSORS,
    DATA_UTILITY,
    DOMAIN,
    HOURLY,
    MONTHLY,
    QUARTER_HOURLY,
    QUARTERLY,
    SIGNAL_RESET_METER,
    WEEKLY,
    YEARLY,
    UtilityMeterEntityStateAttribute,
)

PERIOD2CRON = {
    QUARTER_HOURLY: "{quarter_minute}/15 * * * *",
    HOURLY: "{minute} * * * *",
    DAILY: "{minute} {hour} * * *",
    WEEKLY: "{minute} {hour} * * {weekday}",
    MONTHLY: "{minute} {hour} {day} * *",
    BIMONTHLY: "{minute} {hour} {day} */2 *",
    QUARTERLY: "{minute} {hour} {day} */3 *",
    YEARLY: "{minute} {hour} {day} 1/12 *",
}

_LOGGER = logging.getLogger(__name__)

PRECISION = 3
PAUSED = "paused"
COLLECTING = "collecting"


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize Utility Meter config entry."""
    entry_id = config_entry.entry_id
    registry = er.async_get(hass)
    # Validate + resolve entity registry id to entity_id
    source_entity_id = er.async_validate_entity_id(
        registry, config_entry.options[CONF_SOURCE_SENSOR]
    )

    cron_pattern = None
    delta_values = config_entry.options[CONF_METER_DELTA_VALUES]
    meter_offset = timedelta(days=config_entry.options[CONF_METER_OFFSET])
    meter_type = config_entry.options[CONF_METER_TYPE]
    if meter_type == "none":
        meter_type = None
    name = config_entry.title
    net_consumption = config_entry.options[CONF_METER_NET_CONSUMPTION]
    periodically_resetting = config_entry.options[CONF_METER_PERIODICALLY_RESETTING]
    entry_meter_info = hass.data[DATA_UTILITY][entry_id]
    tariff_entity = entry_meter_info[CONF_TARIFF_ENTITY]
    sensor_always_available = config_entry.options.get(
        CONF_SENSOR_ALWAYS_AVAILABLE, False
    )

    meters = []
    tariffs = config_entry.options[CONF_TARIFFS]

    if not tariffs:
        # Add single sensor, not gated by a tariff selector
        meter_sensor = UtilityMeterSensor(
            cron_pattern=cron_pattern,
            delta_values=delta_values,
            meter_offset=meter_offset,
            meter_type=meter_type,
            name=name,
            net_consumption=net_consumption,
            parent_meter=entry_id,
            periodically_resetting=periodically_resetting,
            source_entity=source_entity_id,
            tariff_entity=tariff_entity,
            tariff=None,
            unique_id=entry_id,
            sensor_always_available=sensor_always_available,
            device=async_entity_id_to_device(hass, source_entity_id),
        )
        meters.append(meter_sensor)
        entry_meter_info[DATA_TARIFF_SENSORS].append(meter_sensor)
    else:
        # Add sensors for each tariff
        for tariff in tariffs:
            meter_sensor = UtilityMeterSensor(
                cron_pattern=cron_pattern,
                delta_values=delta_values,
                meter_offset=meter_offset,
                meter_type=meter_type,
                name=f"{name} {tariff}",
                net_consumption=net_consumption,
                parent_meter=entry_id,
                periodically_resetting=periodically_resetting,
                source_entity=source_entity_id,
                tariff_entity=tariff_entity,
                tariff=tariff,
                unique_id=f"{entry_id}_{tariff}",
                sensor_always_available=sensor_always_available,
                device=async_entity_id_to_device(hass, source_entity_id),
            )
            meters.append(meter_sensor)
            entry_meter_info[DATA_TARIFF_SENSORS].append(meter_sensor)

    async_add_entities(meters)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the utility meter sensor."""
    if discovery_info is None:
        async_create_platform_config_not_supported_issue(
            hass,
            DOMAIN,
            SENSOR_DOMAIN,
            yaml_config_under_integration_supported=True,
            learn_more_url="https://www.home-assistant.io/integrations/utility_meter/",
            logger=_LOGGER,
        )
        return

    meters = []
    for conf in discovery_info.values():
        meter: str = conf[CONF_METER]
        meter_info = hass.data[DATA_UTILITY][meter]
        conf_meter_source = meter_info[CONF_SOURCE_SENSOR]
        conf_meter_unique_id = meter_info.get(CONF_UNIQUE_ID)
        conf_sensor_tariff = conf.get(CONF_TARIFF, "single_tariff")
        conf_sensor_unique_id = (
            f"{conf_meter_unique_id}_{conf_sensor_tariff}"
            if conf_meter_unique_id
            else None
        )
        conf_meter_name = meter_info.get(CONF_NAME, meter)
        conf_sensor_tariff = conf.get(CONF_TARIFF)

        suggested_entity_id = None
        if conf_sensor_tariff:
            conf_sensor_name = f"{conf_meter_name} {conf_sensor_tariff}"
            slug = slugify(f"{meter} {conf_sensor_tariff}")
            suggested_entity_id = f"sensor.{slug}"
        else:
            conf_sensor_name = conf_meter_name

        conf_meter_type = meter_info.get(CONF_METER_TYPE)
        conf_meter_offset = meter_info[CONF_METER_OFFSET]
        conf_meter_delta_values = meter_info[CONF_METER_DELTA_VALUES]
        conf_meter_net_consumption = meter_info[CONF_METER_NET_CONSUMPTION]
        conf_meter_periodically_resetting = meter_info[
            CONF_METER_PERIODICALLY_RESETTING
        ]
        conf_meter_tariff_entity = meter_info.get(CONF_TARIFF_ENTITY)
        conf_cron_pattern = meter_info.get(CONF_CRON_PATTERN)
        conf_sensor_always_available = meter_info[CONF_SENSOR_ALWAYS_AVAILABLE]
        meter_sensor = UtilityMeterSensor(
            cron_pattern=conf_cron_pattern,
            delta_values=conf_meter_delta_values,
            meter_offset=conf_meter_offset,
            meter_type=conf_meter_type,
            name=conf_sensor_name,
            net_consumption=conf_meter_net_consumption,
            parent_meter=meter,
            periodically_resetting=conf_meter_periodically_resetting,
            source_entity=conf_meter_source,
            tariff_entity=conf_meter_tariff_entity,
            tariff=conf_sensor_tariff,
            unique_id=conf_sensor_unique_id,
            suggested_entity_id=suggested_entity_id,
            sensor_always_available=conf_sensor_always_available,
        )
        meters.append(meter_sensor)

        meter_info[DATA_TARIFF_SENSORS].append(meter_sensor)

    async_add_entities(meters)


@dataclass
class UtilitySensorExtraStoredData(SensorExtraStoredData):
    """Object to hold extra stored data."""

    last_period: Decimal
    last_reset: datetime | None
    last_valid_state: Decimal | None
    status: str
    input_device_class: SensorDeviceClass | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the utility sensor data."""
        data = super().as_dict()
        data["last_period"] = str(self.last_period)
        if isinstance(self.last_reset, (datetime)):
            data["last_reset"] = self.last_reset.isoformat()
        data["last_valid_state"] = (
            str(self.last_valid_state) if self.last_valid_state is not None else None
        )
        data["status"] = self.status
        data["input_device_class"] = str(self.input_device_class)

        return data

    @classmethod
    @override
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize a stored sensor state from a dict."""
        extra = SensorExtraStoredData.from_dict(restored)
        if extra is None:
            return None

        try:
            last_period: Decimal = Decimal(restored["last_period"])
            last_reset: datetime | None = dt_util.parse_datetime(restored["last_reset"])
            last_valid_state: Decimal | None = (
                Decimal(restored["last_valid_state"])
                if restored.get("last_valid_state")
                else None
            )
            status: str = restored["status"]
            input_device_class = try_parse_enum(
                SensorDeviceClass, restored.get("input_device_class")
            )
        except KeyError:
            # restored is a dict, but does not have all values
            return None
        except InvalidOperation:
            # last_period is corrupted
            return None

        return cls(
            extra.native_value,
            extra.native_unit_of_measurement,
            last_period,
            last_reset,
            last_valid_state,
            status,
            input_device_class,
        )


class UtilityMeterSensor(RestoreSensor):
    """Representation of an utility meter sensor."""

    _attr_translation_key = "utility_meter"
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({UtilityMeterEntityStateAttribute.NEXT_RESET})

    def __init__(
        self,
        *,
        cron_pattern,
        delta_values,
        meter_offset,
        meter_type,
        name,
        net_consumption,
        parent_meter,
        periodically_resetting,
        source_entity,
        tariff_entity,
        tariff,
        unique_id,
        sensor_always_available,
        suggested_entity_id=None,
        device=None,
    ):
        """Initialize the Utility Meter sensor."""
        self._attr_unique_id = unique_id
        self.device_entry = device
        self.entity_id = suggested_entity_id
        self._parent_meter = parent_meter
        self._sensor_source_id = source_entity
        self._last_period = Decimal(0)
        self._last_reset = dt_util.utcnow()
        self._last_valid_state = None
        self._collecting = None
        self._availability_listener: CALLBACK_TYPE | None = None
        self._attr_name = name
        self._input_device_class = None
        self._attr_native_unit_of_measurement = None
        self._period = meter_type
        if meter_type is not None:
            # For backwards compatibility reasons we convert
            # the period and offset into a cron pattern
            self._cron_pattern = PERIOD2CRON[meter_type].format(
                minute=meter_offset.seconds % 3600 // 60,
                quarter_minute=meter_offset.seconds // 60 % 15,
                hour=meter_offset.seconds // 3600,
                day=meter_offset.days + 1,
                weekday=meter_offset.days % 7 + 1,
            )
            _LOGGER.debug("CRON pattern: %s", self._cron_pattern)
        else:
            self._cron_pattern = cron_pattern
        self._sensor_always_available = sensor_always_available
        self._sensor_delta_values = delta_values
        self._sensor_net_consumption = net_consumption
        self._sensor_periodically_resetting = periodically_resetting
        self._tariff = tariff
        self._tariff_entity = tariff_entity
        self._next_reset = None
        self._current_tz = None
        self._config_scheduler()

    def _config_scheduler(self, start_time: datetime | None = None) -> None:
        self.scheduler = (
            CronSim(
                self._cron_pattern,
                start_time
                or dt_util.now(
                    dt_util.get_default_time_zone()
                ),  # we need timezone for DST purposes (see issue #102984)
            )
            if self._cron_pattern
            else None
        )

    def start(self, attributes: Mapping[str, Any]) -> None:
        """Initialize unit and state upon source initial update."""
        if self.hass is None or not self.enabled:
            return
        self._input_device_class = attributes.get(EntityStateAttribute.DEVICE_CLASS)
        self._attr_native_unit_of_measurement = attributes.get(
            EntityStateAttribute.UNIT_OF_MEASUREMENT
        )
        self._attr_native_value = 0
        self.async_write_ha_state()

    @staticmethod
    def _validate_state(state: State | None) -> Decimal | None:
        """Parse the state as a Decimal if available."""
        try:
            return (
                None
                if state is None or state.state in [STATE_UNAVAILABLE, STATE_UNKNOWN]
                else Decimal(state.state)
            )
        except DecimalException:
            return None

    def calculate_adjustment(
        self, old_state: State | None, new_state: State
    ) -> Decimal | None:
        """Calculate the adjustment based on the old and new state."""

        # First check if the new_state is valid (see discussion in PR #88446)
        if (new_state_val := self._validate_state(new_state)) is None:
            _LOGGER.warning("Invalid state %s", new_state.state)
            return None

        if self._sensor_delta_values:
            return new_state_val

        if (
            not self._sensor_periodically_resetting
            and self._last_valid_state is not None
        ):
            return new_state_val - self._last_valid_state

        if (old_state_val := self._validate_state(old_state)) is not None:
            return new_state_val - old_state_val

        _LOGGER.debug(
            "%s received an invalid state change coming from %s (%s > %s)",
            self.name,
            self._sensor_source_id,
            old_state.state if old_state else None,
            new_state_val,
        )
        return None

    @callback
    def _subscribe_availability(self) -> None:
        """Track source availability while this tariff is not collecting."""
        if self._sensor_always_available or self._availability_listener is not None:
            return
        self._availability_listener = async_track_state_change_event(
            self.hass,
            [self._sensor_source_id],
            self._async_source_availability_change,
        )

    @callback
    def _unsubscribe_availability(self) -> None:
        """Stop tracking source availability separately."""
        if self._availability_listener is not None:
            self._availability_listener()
            self._availability_listener = None

    @callback
    def _async_source_availability_change(
        self, event: Event[EventStateChangedData]
    ) -> None:
        """Update availability when paused and source availability changes."""
        source_state = self.hass.states.get(self._sensor_source_id)
        available = source_state is not None and source_state.state != STATE_UNAVAILABLE
        if self._attr_available == available:
            return
        self._attr_available = available
        self.async_write_ha_state()

    @callback
    def async_reading(self, event: Event[EventStateChangedData]) -> None:
        """Handle the sensor state changes."""
        if (
            source_state := self.hass.states.get(self._sensor_source_id)
        ) is None or source_state.state == STATE_UNAVAILABLE:
            if not self._sensor_always_available:
                self._attr_available = False
                self.async_write_ha_state()
            return

        old_state = event.data["old_state"]
        new_state = event.data["new_state"]
        if new_state is None:
            return

        was_available = self._attr_available
        self._attr_available = True
        new_state_attributes: Mapping[str, Any] = new_state.attributes or {}

        # First check if the new_state is valid (see discussion in PR #88446)
        if (new_state_val := self._validate_state(new_state)) is None:
            _LOGGER.warning(
                "%s received an invalid new state from %s : %s",
                self.name,
                self._sensor_source_id,
                new_state.state,
            )
            if not was_available:
                self.async_write_ha_state()
            return

        if self.native_value is None:
            # First state update initializes the utility_meter sensors
            parent_meter_info = self.hass.data[DATA_UTILITY][self._parent_meter]
            for sensor in parent_meter_info[DATA_TARIFF_SENSORS]:
                sensor.start(new_state_attributes)
                if self.native_unit_of_measurement is None:
                    _LOGGER.warning(
                        "Source sensor %s has no unit of measurement. Please %s",
                        self._sensor_source_id,
                        _suggest_report_issue(self.hass, self._sensor_source_id),
                    )

        if (
            adjustment := self.calculate_adjustment(old_state, new_state)
        ) is not None and (self._sensor_net_consumption or adjustment >= 0):
            # If net_consumption is off, the adjustment must be non-negative
            self._attr_native_value += adjustment  # type: ignore[operator] # self._attr_native_value will be set to by the start function if it is None, therefore it always has a valid Decimal value at this line

        self._input_device_class = new_state_attributes.get(
            EntityStateAttribute.DEVICE_CLASS
        )
        self._attr_native_unit_of_measurement = new_state_attributes.get(
            EntityStateAttribute.UNIT_OF_MEASUREMENT
        )
        self._last_valid_state = new_state_val
        self.async_write_ha_state()

    @callback
    def async_tariff_change(self, event: Event[EventStateChangedData]) -> None:
        """Handle tariff changes."""
        if (new_state := event.data["new_state"]) is None:
            return

        old_state = event.data["old_state"]
        if old_state is not None and old_state.state == new_state.state:
            # Only the attributes changed, the tariff is still the same
            return

        self._change_status(new_state.state)

    @callback
    def _update_availability_from_source(self) -> bool:
        """Sync availability with the current source state."""
        if self._sensor_always_available:
            return False
        source_state = self.hass.states.get(self._sensor_source_id)
        if source_state is None:
            return False
        available = source_state.state != STATE_UNAVAILABLE
        if self._attr_available == available:
            return False
        self._attr_available = available
        return True

    def _change_status(self, tariff: str) -> None:
        if self._collecting:
            self._collecting()
        self._collecting = None

        if self._tariff == tariff:
            self._unsubscribe_availability()
            self._collecting = async_track_state_change_event(
                self.hass, [self._sensor_source_id], self.async_reading
            )
        else:
            self._subscribe_availability()

        self._update_availability_from_source()

        # Reset the last_valid_state during state change
        # because if the last state before the tariff
        # change was invalid, there is no way to know how
        # much "adjustment" counts for which tariff.
        # Therefore, we set the last_valid_state to None
        # and let the fallback mechanism handle the case
        # that the old state was valid
        self._last_valid_state = None

        _LOGGER.debug(
            "%s - %s - source <%s>",
            self.name,
            COLLECTING if self._collecting is not None else PAUSED,
            self._sensor_source_id,
        )

        self.async_write_ha_state()

    async def _program_reset(self):
        """Program the reset of the utility meter."""
        if self.scheduler:
            self._next_reset = next(self.scheduler)

            _LOGGER.debug("Next reset of %s is %s", self.entity_id, self._next_reset)
            self.async_on_remove(
                async_track_point_in_time(
                    self.hass,
                    self._async_reset_meter,
                    self._next_reset,
                )
            )
            self.async_write_ha_state()

    async def _async_reset_meter(self, event):
        """Reset the utility meter status."""

        await self.async_reset_meter(self._tariff_entity)

        await self._program_reset()

    async def async_reset_meter(self, entity_id):
        """Reset meter."""
        if self._tariff_entity is not None and self._tariff_entity != entity_id:
            return
        if (
            self._tariff_entity is None
            and entity_id is not None
            and self.entity_id != entity_id
        ):
            return
        _LOGGER.debug("Reset utility meter <%s>", self.entity_id)
        self._last_reset = dt_util.utcnow()
        self._last_period = (
            Decimal(self.native_value) if self.native_value else Decimal(0)
        )
        self._attr_native_value = 0
        self.async_write_ha_state()

    async def async_calibrate(self, value):
        """Calibrate the Utility Meter with a given value."""
        _LOGGER.debug("Calibrate %s = %s type(%s)", self.name, value, type(value))
        self._attr_native_value = Decimal(str(value))
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        # track current timezone in case it changes
        # and we need to reconfigure the scheduler
        self._current_tz = self.hass.config.time_zone

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_RESET_METER, self.async_reset_meter
            )
        )

        if (last_sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = last_sensor_data.native_value
            self._input_device_class = last_sensor_data.input_device_class
            self._attr_native_unit_of_measurement = (
                last_sensor_data.native_unit_of_measurement
            )
            self._last_period = last_sensor_data.last_period
            self._last_reset = last_sensor_data.last_reset
            self._last_valid_state = last_sensor_data.last_valid_state
            if last_sensor_data.status == COLLECTING:
                # No-op to allow cancelling the collection on tariff change
                self._collecting = async_noop
            # Reconfigure the scheduler from the restored last_reset so that
            # next_reset is not shifted forward on entity restore/rename.
            self._config_scheduler(
                dt_util.as_local(self._last_reset) if self._last_reset else None
            )

        self._update_availability_from_source()

        await self._program_reset()

        @callback
        def async_source_tracking(event):
            """Wait for source to be ready, then start meter."""
            if self._tariff_entity is not None:
                _LOGGER.debug(
                    "<%s> tracks utility meter %s", self.name, self._tariff_entity
                )
                self.async_on_remove(
                    async_track_state_change_event(
                        self.hass, [self._tariff_entity], self.async_tariff_change
                    )
                )

                tariff_entity_state = self.hass.states.get(self._tariff_entity)
                if not tariff_entity_state:
                    # The utility meter is not yet added
                    self._subscribe_availability()
                    if self._update_availability_from_source():
                        self.async_write_ha_state()
                    return

                self._change_status(tariff_entity_state.state)
                return

            _LOGGER.debug(
                "<%s> collecting %s from %s",
                self.name,
                self.native_unit_of_measurement,
                self._sensor_source_id,
            )
            self._collecting = async_track_state_change_event(
                self.hass, [self._sensor_source_id], self.async_reading
            )
            if self._update_availability_from_source():
                self.async_write_ha_state()

        self.async_on_remove(async_at_started(self.hass, async_source_tracking))

        async def async_track_time_zone(event):
            """Reconfigure Scheduler after time zone changes."""

            if self._current_tz != self.hass.config.time_zone:
                self._current_tz = self.hass.config.time_zone

                self._config_scheduler()
                await self._program_reset()

        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, async_track_time_zone)
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        if self._collecting:
            self._collecting()
        self._collecting = None
        self._unsubscribe_availability()

    @property
    @override
    def device_class(self) -> SensorDeviceClass | None:
        """Return the device class of the sensor."""
        # A meter sums the source, so a device class without a total state
        # class, such as power, does not describe the meter. Temperature deltas
        # keep theirs, so statistics convert the sum as a delta.
        if self._input_device_class is not None and (
            self._input_device_class == SensorDeviceClass.TEMPERATURE_DELTA
            or DEVICE_CLASS_STATE_CLASSES.get(
                self._input_device_class, {SensorStateClass.TOTAL}
            )
            & {SensorStateClass.TOTAL, SensorStateClass.TOTAL_INCREASING}
        ):
            return self._input_device_class
        if (
            self.native_unit_of_measurement
            in DEVICE_CLASS_UNITS[SensorDeviceClass.ENERGY]
        ):
            return SensorDeviceClass.ENERGY
        return None

    @property
    @override
    def state_class(self) -> SensorStateClass:
        """Return the state class of the sensor."""
        if self._sensor_net_consumption:
            return SensorStateClass.TOTAL
        if (
            self._input_device_class is not None
            and SensorStateClass.TOTAL_INCREASING
            not in DEVICE_CLASS_STATE_CLASSES.get(
                self._input_device_class, {SensorStateClass.TOTAL_INCREASING}
            )
        ):
            return SensorStateClass.TOTAL
        return SensorStateClass.TOTAL_INCREASING

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the sensor."""
        state_attr: dict[str, Any] = {
            UtilityMeterEntityStateAttribute.STATUS: (
                PAUSED if self._collecting is None else COLLECTING
            ),
            UtilityMeterEntityStateAttribute.LAST_PERIOD: str(self._last_period),
            UtilityMeterEntityStateAttribute.LAST_VALID_STATE: str(
                self._last_valid_state
            ),
        }
        if self._tariff is not None:
            state_attr[UtilityMeterEntityStateAttribute.TARIFF] = self._tariff
        # last_reset in utility meter was used before last_reset was added for long term
        # statistics in base sensor. base sensor only supports last reset
        # sensors with state_class set to total.
        # To avoid a breaking change we set last_reset directly
        # in extra state attributes.
        if last_reset := self._last_reset:
            state_attr[UtilityMeterEntityStateAttribute.LAST_RESET] = (
                last_reset.isoformat()
            )
        if self._next_reset is not None:
            state_attr[UtilityMeterEntityStateAttribute.NEXT_RESET] = (
                self._next_reset.isoformat()
            )

        return state_attr

    @property
    @override
    def extra_restore_state_data(self) -> UtilitySensorExtraStoredData:
        """Return sensor specific state data to be restored."""
        return UtilitySensorExtraStoredData(
            self.native_value,
            self.native_unit_of_measurement,
            self._last_period,
            self._last_reset,
            self._last_valid_state,
            PAUSED if self._collecting is None else COLLECTING,
            self._input_device_class,
        )

    @override
    async def async_get_last_sensor_data(self) -> UtilitySensorExtraStoredData | None:
        """Restore Utility Meter Sensor Extra Stored Data."""
        if (restored_last_extra_data := await self.async_get_last_extra_data()) is None:
            return None

        return UtilitySensorExtraStoredData.from_dict(
            restored_last_extra_data.as_dict()
        )
