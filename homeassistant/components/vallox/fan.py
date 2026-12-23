"""Support for the Vallox ventilation unit fan."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any, NamedTuple, override

from vallox_websocket_api import ValloxApiException, ValloxInvalidInputException

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import (
    DOMAIN,
    METRIC_KEY_PROFILE_FAN_SPEED_AWAY,
    METRIC_KEY_PROFILE_FAN_SPEED_BOOST,
    METRIC_KEY_PROFILE_FAN_SPEED_HOME,
    PRESET_MODE_TO_VALLOX_PROFILE,
    PROFILE_DURATION_INDEFINITE,
    VALLOX_PROFILE_TO_PRESET_MODE,
)
from .coordinator import ValloxConfigEntry, ValloxDataUpdateCoordinator
from .entity import ValloxEntity


class ExtraStateAttributeDetails(NamedTuple):
    """Extra state attribute details."""

    description: str
    metric_key: str


# Deprecated, remove in 2027.7: the fan speed number entities replace these.
EXTRA_STATE_ATTRIBUTES = (
    ExtraStateAttributeDetails(
        description="fan_speed_home", metric_key=METRIC_KEY_PROFILE_FAN_SPEED_HOME
    ),
    ExtraStateAttributeDetails(
        description="fan_speed_away", metric_key=METRIC_KEY_PROFILE_FAN_SPEED_AWAY
    ),
    ExtraStateAttributeDetails(
        description="fan_speed_boost", metric_key=METRIC_KEY_PROFILE_FAN_SPEED_BOOST
    ),
)


def _convert_to_int(value: StateType) -> int | None:
    if isinstance(value, (int, float)):
        return int(value)

    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ValloxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the fan device."""
    coordinator = entry.runtime_data

    device = ValloxFanEntity(entry.data[CONF_NAME], coordinator)

    async_add_entities([device])


class ValloxFanEntity(ValloxEntity, FanEntity):
    """Representation of the fan."""

    _attr_name = None
    _attr_translation_key = "ventilation"
    _attr_supported_features = (
        FanEntityFeature.PRESET_MODE
        | FanEntityFeature.SET_SPEED
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.TURN_ON
    )

    def __init__(
        self,
        name: str,
        coordinator: ValloxDataUpdateCoordinator,
    ) -> None:
        """Initialize the fan."""
        super().__init__(name, coordinator)

        self._attr_unique_id = str(self._device_uuid)
        self._attr_preset_modes = list(PRESET_MODE_TO_VALLOX_PROFILE)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if device is on."""
        return self.coordinator.data.is_switched_on

    @property
    @override
    def preset_mode(self) -> str | None:
        """Return the current preset mode."""
        vallox_profile = self.coordinator.data.profile
        return VALLOX_PROFILE_TO_PRESET_MODE.get(vallox_profile)

    @property
    @override
    def percentage(self) -> int | None:
        """Return the current speed as a percentage."""

        vallox_profile = self.coordinator.data.profile
        return _convert_to_int(self.coordinator.data.get_fan_speed(vallox_profile))

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, int | None]:
        """Return device specific state attributes."""
        data = self.coordinator.data

        return {
            attr.description: _convert_to_int(data.get(attr.metric_key))
            for attr in EXTRA_STATE_ATTRIBUTES
        }

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode.

        Presets with a timer run for the duration stored on the unit.
        """
        await self.async_set_preset_mode_with_duration(preset_mode)

    async def async_set_preset_mode_with_duration(
        self,
        preset_mode: str,
        duration: timedelta | None = None,
        no_time_limit: bool = False,
    ) -> None:
        """Activate a preset for a duration, without a time limit, or as stored."""
        if no_time_limit:
            vallox_duration: int | None = PROFILE_DURATION_INDEFINITE
        elif duration is not None:
            # The schema only accepts whole minutes.
            vallox_duration = duration // timedelta(minutes=1)
        else:
            # set_profile() uses the duration stored on the unit for None.
            vallox_duration = None

        await self._async_set_preset_mode_internal(preset_mode, vallox_duration)

        # This state change affects other entities like
        # sensors. Force an immediate update that can be
        # observed by all parties involved.
        await self.coordinator.async_request_refresh()

    @override
    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the device on."""
        if percentage == 0:
            await self.async_turn_off()
            return

        update_needed = False

        try:
            # Set speed before the preset. For a preset without a speed setting
            # (e.g. Fireplace), set_fan_speed() raises before sending anything, so
            # the call fails without changing the unit. And a unit goes straight
            # to the new speed when the preset switches below.
            if percentage is not None:
                await self._async_set_percentage_internal(percentage, preset_mode)
                update_needed = True

            if preset_mode:
                await self._async_set_preset_mode_internal(preset_mode)
                update_needed = True

            # Last, so the unit starts in its final preset and speed.
            await self._async_set_power(True)
            update_needed = True
        finally:
            if update_needed:
                await self.coordinator.async_request_refresh()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the device off."""
        await self._async_set_power(False)
        await self.coordinator.async_request_refresh()

    @override
    async def async_set_percentage(self, percentage: int) -> None:
        """Set the speed of the fan, as a percentage."""
        if percentage == 0:
            await self.async_turn_off()
            return

        await self._async_set_percentage_internal(percentage)
        await self.coordinator.async_request_refresh()

    async def _async_set_power(self, on: bool) -> None:
        try:
            if on:
                await self.coordinator.client.switch_on()
            else:
                await self.coordinator.client.switch_off()
        except ValloxApiException as err:
            raise HomeAssistantError("Failed to set power mode") from err

    async def _async_set_preset_mode_internal(
        self, preset_mode: str, vallox_duration: int | None = None
    ) -> None:
        """Set new preset mode, for vallox_duration minutes if given."""
        try:
            await self.coordinator.client.set_profile(
                PRESET_MODE_TO_VALLOX_PROFILE[preset_mode], vallox_duration
            )
        except ValloxApiException as err:
            if vallox_duration is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="failed_to_set_preset_mode",
                    translation_placeholders={"preset_mode": preset_mode},
                ) from err

            if vallox_duration == PROFILE_DURATION_INDEFINITE:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="failed_to_set_preset_mode_without_time_limit",
                    translation_placeholders={"preset_mode": preset_mode},
                ) from err

            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_to_set_preset_mode_for_duration",
                translation_placeholders={
                    "preset_mode": preset_mode,
                    "duration": str(vallox_duration),
                },
            ) from err

    async def _async_set_percentage_internal(
        self, percentage: int, preset_mode: str | None = None
    ) -> None:
        """Set the fan speed of the given preset, or of the current preset."""
        vallox_profile = (
            PRESET_MODE_TO_VALLOX_PROFILE[preset_mode]
            if preset_mode is not None
            else self.coordinator.data.profile
        )

        try:
            await self.coordinator.client.set_fan_speed(vallox_profile, percentage)
        except ValloxInvalidInputException as err:
            # The service schema limits the percentage to 0-100, so only the
            # preset can be rejected here.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="preset_without_fan_speed",
                translation_placeholders={
                    "preset_mode": VALLOX_PROFILE_TO_PRESET_MODE.get(
                        vallox_profile, vallox_profile.name
                    )
                },
            ) from err
        except ValloxApiException as err:
            raise HomeAssistantError("Failed to set fan speed") from err
