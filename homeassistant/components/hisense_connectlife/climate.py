"""Platform for Hisense AC climate integration."""

from collections.abc import Callable
from datetime import datetime
import logging
import time
from typing import Any, override

from connectlife_cloud import DeviceInfo as HisenseDeviceInfo
from connectlife_cloud.mode_converter import (
    find_device_value_for_ha_fan_mode,
    find_device_value_for_ha_mode,
    get_ha_fan_mode_string,
    get_ha_mode_string,
)

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    DOMAIN,
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
    FAN_ULTRA_HIGH,
    FAN_ULTRA_LOW,
    MAX_TEMP,
    MIN_TEMP,
    StatusKey,
)
from .coordinator import HisenseConnectLifeConfigEntry, HisenseDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# Fan mode mapping: HA string format to HA constant
# This ensures consistent mapping throughout the code
HA_FAN_STR_TO_CONST = {
    "auto": FAN_AUTO,
    "low": FAN_LOW,
    "medium": FAN_MEDIUM,
    "high": FAN_HIGH,
    "ultra_low": FAN_ULTRA_LOW,
    "medium_low": FAN_MEDIUM_LOW,
    "ultra_high": FAN_ULTRA_HIGH,
    "medium_high": FAN_MEDIUM_HIGH,
}

# Reverse mapping: HA constant to string format
HA_FAN_CONST_TO_STR = {v: k for k, v in HA_FAN_STR_TO_CONST.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HisenseConnectLifeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Hisense AC climate platform."""
    coordinator: HisenseDataUpdateCoordinator = config_entry.runtime_data
    devices = coordinator.data
    _LOGGER.debug("Coordinator data after refresh: %s", devices)

    if not devices:
        _LOGGER.debug("No devices found in coordinator data")
        return

    entities = []
    for device in devices.values():
        _LOGGER.debug("Processing device: %s", device.to_dict())
        if isinstance(device, HisenseDeviceInfo) and device.is_supported():
            entity = HisenseClimate(coordinator, device)
            entities.append(entity)
    if not entities:
        _LOGGER.debug("No supported devices found")
        return
    async_add_entities(entities)


class HisenseClimate(CoordinatorEntity[HisenseDataUpdateCoordinator], ClimateEntity):
    """Hisense AC Climate entity."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "climate"

    def __init__(
        self,
        coordinator: HisenseDataUpdateCoordinator,
        device: HisenseDeviceInfo,
    ) -> None:
        """Initialize the climate entity."""
        super().__init__(coordinator)
        self._coordinator = coordinator
        self._device_id: str | None = device.puid
        self._attr_unique_id = device.device_id or self._device_id

        # Set device-specific attributes
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_target_temperature_step = (
            0.5 if device.feature_code == "19901" else 1.0
        )

        # Initialize default temperature range (will be updated based on device capabilities)
        self._attr_min_temp = MIN_TEMP
        self._attr_max_temp = MAX_TEMP

        # State tracking
        self.has_auto = False
        self._last_command_time = 0.0
        self._cooldown_unsub: Callable[[], None] | None = None
        self.wait_time = 3
        self._cached_target_temp: float | None = None
        self._cached_hvac_mode = HVACMode.OFF
        self._cached_fan_mode: str | None = None
        self._cached_swing_mode = SWING_OFF
        self._unavailable_logged = False

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.device_id or device.puid)},
            name=device.name,
            manufacturer="Hisense",
            model=f"{device.type_name} ({device.feature_name})",
        )
        # Initialize parser and type codes to default values
        self._parser = None
        self.static_data = None
        self._current_type_code = device.type_code
        self._current_feature_code = device.feature_code

        # Parser availability is optional; initialize an OFF-only fallback.
        self._attr_hvac_modes = [HVACMode.OFF]
        self._attr_fan_modes = None
        self._attr_swing_modes = None
        device_type = device.get_device_type()
        device_id = device.device_id or self._device_id
        if device_id:
            self._parser = coordinator.api_client.parsers.get(device_id)
            self.static_data = coordinator.api_client.static_data.get(device_id)

        if device_type:
            self._current_type_code = device_type.type_code
            self._current_feature_code = device_type.feature_code

        if self._parser:
            _LOGGER.debug(
                "Using parser for device type %s-%s",
                self._current_type_code,
                self._current_feature_code,
            )
            self._setup_hvac_modes()
            self._setup_fan_modes()
            self._setup_swing_modes()

        # Unit follows the device flag. A missing Fahrenheit range must not
        # leave raw Fahrenheit values labeled as Celsius.
        fahrenheit = device.status.get(StatusKey.T_TEMP_TYPE) == "1"
        if fahrenheit:
            self._attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
            self._attr_min_temp = round(
                TemperatureConverter.convert(
                    MIN_TEMP,
                    UnitOfTemperature.CELSIUS,
                    UnitOfTemperature.FAHRENHEIT,
                )
            )
            self._attr_max_temp = round(
                TemperatureConverter.convert(
                    MAX_TEMP,
                    UnitOfTemperature.CELSIUS,
                    UnitOfTemperature.FAHRENHEIT,
                )
            )

        if self._parser:
            target_temp_attr = self._parser.attributes.get(StatusKey.TARGET_TEMP)
            temperature_ranges: list[tuple[int, int]] = []
            if target_temp_attr and target_temp_attr.value_range:
                for item in target_temp_attr.value_range.split(","):
                    item = item.strip()
                    if "~" in item:
                        lower, upper = map(int, item.split("~"))
                        temperature_ranges.append((lower, upper))

            if fahrenheit and len(temperature_ranges) > 1:
                self._attr_min_temp, self._attr_max_temp = temperature_ranges[1]
            elif temperature_ranges and not fahrenheit:
                self._attr_min_temp, self._attr_max_temp = temperature_ranges[0]

            if device_type:
                _LOGGER.debug(
                    "Temperature config for %s-%s: unit=%s, range=%s-%s",
                    device_type.type_code,
                    device_type.feature_code,
                    self._attr_native_temperature_unit,
                    self._attr_min_temp,
                    self._attr_max_temp,
                )

    def _setup_hvac_modes(self):
        """Set up available HVAC modes based on device capabilities."""

        # Always include OFF mode
        modes = [HVACMode.OFF]
        has_heat = "1"
        if self.static_data:
            has_heat = self.static_data.get("Mode_settings")

        # Get work mode attribute from parser
        work_mode_attr = self._parser.attributes.get(StatusKey.MODE)
        if work_mode_attr and work_mode_attr.value_map:
            # Use library function to convert mode strings
            available_ha_modes = set()
            for key in work_mode_attr.value_map:
                ha_mode_str = get_ha_mode_string(work_mode_attr.value_map, key)
                if ha_mode_str:
                    try:
                        ha_mode = HVACMode(ha_mode_str)
                        # Special handling for heat mode - check static data
                        if ha_mode == HVACMode.HEAT and has_heat != "1":
                            continue
                        available_ha_modes.add(ha_mode)
                    except ValueError:
                        # Invalid mode string, skip
                        continue

            # Add modes in preferred order
            desired_order = [
                HVACMode.COOL,
                HVACMode.HEAT,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
                HVACMode.AUTO,
            ]
            modes.extend(mode for mode in desired_order if mode in available_ha_modes)

        self._attr_hvac_modes = modes

    def _setup_fan_modes(self):
        """Set up available fan modes based on device capabilities."""
        if not self._parser:
            return

        position6_damper_control = "9"
        if self.static_data:
            position6_damper_control = self.static_data.get("Wind_speed_gear_selection")

        fan_modes = []
        fan_speed_attr = self._parser.attributes.get(StatusKey.FAN_SPEED)
        if fan_speed_attr and fan_speed_attr.value_map:
            # Use library function to convert fan mode strings and map to HA constants
            for key in fan_speed_attr.value_map:
                ha_fan_mode_str = get_ha_fan_mode_string(fan_speed_attr.value_map, key)
                if ha_fan_mode_str and ha_fan_mode_str in HA_FAN_STR_TO_CONST:
                    ha_fan_const = HA_FAN_STR_TO_CONST[ha_fan_mode_str]
                    if ha_fan_const not in fan_modes:
                        fan_modes.append(ha_fan_const)
                        if ha_fan_const == FAN_AUTO:
                            self.has_auto = True

        if fan_modes:
            # Filter modes based on position6_damper_control
            if position6_damper_control != "9":
                # When it's 9: has 056789, when it's 7: has 0579
                fan_modes = [
                    mode
                    for mode in fan_modes
                    if mode not in (FAN_MEDIUM_LOW, FAN_MEDIUM_HIGH)
                ]
            self._attr_fan_modes = fan_modes

    def _setup_swing_modes(self):
        """Set up available swing modes based on device capabilities."""
        if not self._parser:
            return
        left_and_right = "1"
        upper_and_lower = "1"
        if self.static_data:
            left_and_right = self.static_data.get("Left_and_right_damper_control")
            upper_and_lower = self.static_data.get("Upper_and_lower_damper_control")
        swing_modes = [SWING_OFF]

        # Check for vertical swing support (t_up_down)
        vertical_swing_attr = self._parser.attributes.get(StatusKey.SWING)
        if vertical_swing_attr and vertical_swing_attr.value_map:
            if upper_and_lower == "1":
                swing_modes.append(SWING_VERTICAL)

        if self._current_feature_code == "199":
            self._attr_swing_modes = swing_modes
            _LOGGER.debug(
                "Device %s only supports vertical swing (SWING_VERTICAL)",
                self._device_id,
            )
            return

        # Otherwise continue checking horizontal swing
        horizontal_swing_attr = self._parser.attributes.get(StatusKey.HORIZONTAL_SWING)
        if horizontal_swing_attr and horizontal_swing_attr.value_map:
            if SWING_VERTICAL in swing_modes:
                if left_and_right == "1":
                    swing_modes.append(SWING_HORIZONTAL)
                    swing_modes.append(SWING_BOTH)
            elif left_and_right == "1":
                swing_modes.append(SWING_HORIZONTAL)

        self._attr_swing_modes = swing_modes
        _LOGGER.debug("Available swing modes: %s", swing_modes)

    @property
    def _device(self) -> HisenseDeviceInfo | None:
        """Get current device data from coordinator."""
        if not self._device_id:
            return None
        device = self._coordinator.get_device(self._device_id)
        if device:
            _LOGGER.debug(
                "Retrieved device %s with status: %s", self._device_id, device.status
            )
        return device

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and self._device is not None and self._device.is_online

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        if not self._device:
            return None
        temp = self._device.get_status_value(StatusKey.TEMPERATURE)
        return float(temp) if temp else None

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        if not self._device:
            return None
        temp = self._device.get_status_value(StatusKey.TARGET_TEMP)
        return float(temp) if temp else None

    @property
    @override
    def hvac_mode(self) -> HVACMode:
        """Return hvac operation mode."""
        if self._command_pending():
            return self._cached_hvac_mode
        if not self._device:
            return HVACMode.OFF

        power = self._device.get_status_value(StatusKey.POWER)
        if not power or power == "0":
            return HVACMode.OFF

        mode = self._device.get_status_value(StatusKey.MODE)
        if not mode:
            return HVACMode.OFF  # Default to OFF if mode is not set

        _LOGGER.debug("Current device %s mode %s", self._current_feature_code, mode)

        # Try to map the mode using the device parser
        if hasattr(self, "_parser") and self._parser:
            work_mode_attr = self._parser.attributes.get(StatusKey.MODE)
            if work_mode_attr and work_mode_attr.value_map:
                ha_mode_str = get_ha_mode_string(work_mode_attr.value_map, mode)
                if ha_mode_str:
                    try:
                        return HVACMode(ha_mode_str)
                    except ValueError:
                        _LOGGER.warning("Invalid mode string: %s", ha_mode_str)

        # Fallback: try direct conversion if mode is already a valid HA mode string
        try:
            return HVACMode(mode)
        except ValueError:
            _LOGGER.warning(
                "Could not convert mode %s to HVACMode, defaulting to OFF", mode
            )
            return HVACMode.OFF

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        if self._command_pending() and self._cached_fan_mode is not None:
            return self._cached_fan_mode
        if not self._device:
            return None

        fan_mode = self._device.get_status_value(StatusKey.FAN_SPEED)
        if not fan_mode:
            return FAN_AUTO  # Default to auto

        # Try to map using device parser
        if hasattr(self, "_parser") and self._parser:
            fan_attr = self._parser.attributes.get(StatusKey.FAN_SPEED)
            if fan_attr and fan_attr.value_map:
                ha_fan_mode_str = get_ha_fan_mode_string(fan_attr.value_map, fan_mode)
                if ha_fan_mode_str and ha_fan_mode_str in HA_FAN_STR_TO_CONST:
                    return HA_FAN_STR_TO_CONST[ha_fan_mode_str]

        # Fallback to the raw value
        return fan_mode

    @property
    @override
    def fan_modes(self) -> list[str] | None:
        """Return the list of available fan modes."""
        fan_modes = self._attr_fan_modes or []
        modes = list(fan_modes)
        if self.hvac_mode == HVACMode.FAN_ONLY:
            if FAN_AUTO in modes:
                modes.remove(FAN_AUTO)
        elif FAN_AUTO not in modes and self.has_auto:
            modes.append(FAN_AUTO)
        return modes

    @property
    @override
    def swing_mode(self) -> str | None:
        """Return the swing setting."""
        if self._command_pending() and self._cached_swing_mode is not None:
            return self._cached_swing_mode
        if not self._device:
            return None
        _LOGGER.debug(
            "Swing mode change %s with status: %s",
            self._current_feature_code,
            self._device.status,
        )
        # Get vertical swing status
        vertical_swing = self._device.get_status_value(StatusKey.SWING)

        # Get horizontal swing status
        horizontal_swing = self._device.get_status_value(StatusKey.HORIZONTAL_SWING)
        # Special handling: if it's a 199 device, force horizontal swing to None (not supported)
        if self._current_feature_code == "199":
            horizontal_swing = None
        # Determine swing mode based on vertical and horizontal settings
        if (not vertical_swing or vertical_swing == "0") and (
            not horizontal_swing or horizontal_swing == "0"
        ):
            return SWING_OFF
        if vertical_swing == "1" and (not horizontal_swing or horizontal_swing == "0"):
            return SWING_VERTICAL
        if (not vertical_swing or vertical_swing == "0") and horizontal_swing == "1":
            return SWING_HORIZONTAL
        if vertical_swing == "1" and horizontal_swing == "1":
            return SWING_BOTH
        return SWING_OFF

    @property
    @override
    def supported_features(self) -> ClimateEntityFeature:
        """Return the list of supported features."""
        features = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        current_mode = self.hvac_mode
        if current_mode not in (HVACMode.FAN_ONLY, HVACMode.DRY, HVACMode.AUTO):
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if current_mode != HVACMode.DRY and self.fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
        if (
            self._current_type_code == "009"
            and self._attr_swing_modes
            and len(self._attr_swing_modes) > 1
        ):
            features |= ClimateEntityFeature.SWING_MODE
        return features

    def _command_pending(self) -> bool:
        """Return whether a recent command should still mask device state."""
        return time.monotonic() - self._last_command_time < self.wait_time

    def _cache_command_state(
        self,
        *,
        hvac_mode: HVACMode | None = None,
        fan_mode: str | None = None,
        swing_mode: str | None = None,
    ) -> None:
        """Remember the state to show until the command cooldown ends."""
        self._cached_hvac_mode = hvac_mode or self.hvac_mode
        if fan_mode is None:
            fan_mode = self.fan_mode
        self._cached_fan_mode = fan_mode or None
        if swing_mode is None:
            swing_mode = self.swing_mode
        self._cached_swing_mode = swing_mode or SWING_OFF
        target_temp = self.native_target_temperature
        self._cached_target_temp = target_temp if target_temp is not None else None
        self._last_command_time = time.monotonic()
        if self._cooldown_unsub is not None:
            self._cooldown_unsub()
        self._cooldown_unsub = async_call_later(
            self.hass, self.wait_time, self._async_publish_after_cooldown
        )
        self.async_write_ha_state()

    @callback
    def _async_publish_after_cooldown(self, _now: datetime) -> None:
        """Publish coordinator state once the command cooldown has elapsed."""
        self._cooldown_unsub = None
        self._last_command_time = 0.0
        super()._handle_coordinator_update()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel the cooldown callback."""
        if self._cooldown_unsub is not None:
            self._cooldown_unsub()
            self._cooldown_unsub = None
        await super().async_will_remove_from_hass()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        hvac_mode: HVACMode | None = kwargs.get(ATTR_HVAC_MODE)
        mode = hvac_mode if hvac_mode is not None else self.hvac_mode
        if ATTR_TEMPERATURE in kwargs and mode in (
            HVACMode.FAN_ONLY,
            HVACMode.DRY,
            HVACMode.AUTO,
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_not_allowed",
            )
        if hvac_mode is not None:
            await self.async_handle_set_hvac_mode_service(hvac_mode)

        temperature = kwargs.get(ATTR_TEMPERATURE)
        _LOGGER.debug("Setting temperature: %s: %s", kwargs, temperature)
        if temperature is None:
            return

        device_id = self._device_id
        if not device_id:
            return
        try:
            await self._coordinator.async_control_device(
                puid=device_id,
                properties={StatusKey.TARGET_TEMP: str(temperature)},
            )
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        if not self._device_id:
            return
        try:
            if hvac_mode == HVACMode.OFF:
                await self.async_turn_off()
                self._cache_command_state(hvac_mode=hvac_mode)
                return
            # Make sure the device is on first
            power = (
                self._device.get_status_value(StatusKey.POWER) if self._device else None
            )
            if not power or power == "0":
                await self.async_turn_on()

            # Find the Hisense mode value for this HA mode
            hisense_mode: str | None = None

            # Convert HVACMode enum to string (e.g., HVACMode.COOL -> "cool")
            mode_str = str(hvac_mode).lower().replace("hvacmode.", "")

            # Try to map using device parser with library function
            if hasattr(self, "_parser") and self._parser:
                work_mode_attr = self._parser.attributes.get(StatusKey.MODE)
                if work_mode_attr and work_mode_attr.value_map:
                    hisense_mode = find_device_value_for_ha_mode(
                        work_mode_attr.value_map, mode_str
                    )
            power = (
                self._device.get_status_value(StatusKey.POWER) if self._device else None
            )
            device_id = self._device_id
            if power == "0" and device_id:
                await self._coordinator.async_control_device(
                    puid=device_id,
                    properties={
                        StatusKey.POWER: "1",  # Turn on
                        StatusKey.MODE: hisense_mode or mode_str,  # Sync set mode
                    },
                )
                self._cache_command_state(hvac_mode=hvac_mode)
                return
            if hisense_mode and device_id:
                _LOGGER.debug(
                    "Setting HVAC mode to %s (Hisense value: %s)",
                    hvac_mode,
                    hisense_mode,
                )
                await self._coordinator.async_control_device(
                    puid=device_id,
                    properties={StatusKey.MODE: hisense_mode},
                )
                self._cache_command_state(hvac_mode=hvac_mode)
            else:
                _LOGGER.error(
                    "Could not find Hisense mode value for HA mode: %s", hvac_mode
                )
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        if not self._device_id:
            return

        try:
            # Map HA fan mode constant to standard string using the global mapping
            ha_fan_mode_str = HA_FAN_CONST_TO_STR.get(fan_mode, fan_mode.lower())

            # Find the Hisense fan mode value using library function
            hisense_fan_mode: str | None = None
            if hasattr(self, "_parser") and self._parser:
                fan_attr = self._parser.attributes.get(StatusKey.FAN_SPEED)
                if fan_attr and fan_attr.value_map:
                    hisense_fan_mode = find_device_value_for_ha_fan_mode(
                        fan_attr.value_map, ha_fan_mode_str
                    )

            # Fallback to the fan mode as is
            if not hisense_fan_mode:
                hisense_fan_mode = fan_mode

            _LOGGER.debug(
                "Setting fan mode to %s (Hisense value: %s)", fan_mode, hisense_fan_mode
            )
            device_id = self._device_id
            if device_id:
                await self._coordinator.async_control_device(
                    puid=device_id,
                    properties={StatusKey.FAN_SPEED: hisense_fan_mode},
                )
                self._cache_command_state(fan_mode=fan_mode)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    @override
    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set new target swing operation."""
        if not self._device_id:
            return
        try:
            properties: dict[str, str] = {}

            # Determine vertical and horizontal swing settings based on mode
            if swing_mode == SWING_OFF:
                properties[StatusKey.SWING] = "0"
                properties[StatusKey.HORIZONTAL_SWING] = "0"
            elif swing_mode == SWING_VERTICAL:
                properties[StatusKey.SWING] = "1"
                properties[StatusKey.HORIZONTAL_SWING] = "0"
            elif swing_mode == SWING_HORIZONTAL:
                properties[StatusKey.SWING] = "0"
                properties[StatusKey.HORIZONTAL_SWING] = "1"
            elif swing_mode == SWING_BOTH:
                properties[StatusKey.SWING] = "1"
                properties[StatusKey.HORIZONTAL_SWING] = "1"

            # Check which properties are supported by the device
            if hasattr(self, "_parser") and self._parser:
                # Only include properties that are supported by the device
                supported_properties: dict[str, str] = {}

                if StatusKey.SWING in properties and self._parser.attributes.get(
                    StatusKey.SWING
                ):
                    supported_properties[StatusKey.SWING] = properties[StatusKey.SWING]

                if StatusKey.HORIZONTAL_SWING in properties and (
                    self._parser.attributes.get(StatusKey.HORIZONTAL_SWING)
                ):
                    supported_properties[StatusKey.HORIZONTAL_SWING] = properties[
                        StatusKey.HORIZONTAL_SWING
                    ]

                # Send the command if we have supported properties
                device_id = self._device_id
                if supported_properties and device_id:
                    _LOGGER.debug(
                        "Setting swing mode to %s with properties: %s",
                        swing_mode,
                        supported_properties,
                    )
                    await self._coordinator.async_control_device(
                        puid=device_id,
                        properties=supported_properties,
                    )
                    self._cache_command_state(swing_mode=swing_mode)

        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    @override
    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        device_id = self._device_id
        if not device_id:
            return
        try:
            _LOGGER.debug("Turning on device %s", device_id)
            await self._coordinator.async_control_device(
                puid=device_id,
                properties={StatusKey.POWER: "1"},
            )
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    @override
    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        device_id = self._device_id
        if not device_id:
            return
        try:
            _LOGGER.debug("Turning off device %s", device_id)
            await self._coordinator.async_control_device(
                puid=device_id,
                properties={StatusKey.POWER: "0"},
            )
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="control_failed",
            ) from err

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        device_id = self._device_id
        if not device_id:
            return
        device = self._coordinator.get_device(device_id)
        self._log_availability(device)
        if not self._command_pending():
            super()._handle_coordinator_update()

    def _log_availability(self, device: HisenseDeviceInfo | None) -> None:
        """Log once when the device becomes unavailable or returns."""
        unavailable = device is None or not device.is_online
        if unavailable == self._unavailable_logged:
            return
        device_id = self._device_id
        if unavailable:
            reason = "it is no longer reported" if device is None else "it is offline"
            _LOGGER.info("Device %s is unavailable because %s", device_id, reason)
        else:
            _LOGGER.info("Device %s is available again", device_id)
        self._unavailable_logged = unavailable
