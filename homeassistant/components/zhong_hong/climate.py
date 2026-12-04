"""Support for ZhongHong HVAC Controller."""

from collections.abc import Callable
from typing import Any, override

import probatio
from zhong_hong_hvac.hvac import HVAC as ZhongHongHVAC

from homeassistant.components.climate import (
    PLATFORM_SCHEMA as CLIMATE_PLATFORM_SCHEMA,
    ClimateEntity,
    ClimateEntityFeature,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import CONF_HOST, CONF_PORT, UnitOfTemperature
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ALL_FAN_MODES,
    BREAKS_IN_HA_VERSION,
    CONF_FAN_MODES,
    CONF_GATEWAY_ADDRESS,
    DEFAULT_GATEWAY_ADDRESS,
    DEFAULT_PORT,
    DOMAIN,
    FAN_MODE_MAP,
    FAN_MODE_REVERSE_MAP,
    INTEGRATION_TITLE,
    LOGGER,
)
from .coordinator import (
    DeviceAddress,
    ZhongHongConfigEntry,
    ZhongHongCoordinator,
    device_unique_id,
)

# The gateway serializes everything onto a single socket, so there is nothing
# to gain from issuing commands in parallel.
PARALLEL_UPDATES = 1

PLATFORM_SCHEMA = CLIMATE_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
        probatio.Optional(
            CONF_GATEWAY_ADDRESS, default=DEFAULT_GATEWAY_ADDRESS
        ): cv.positive_int,
    }
)

ZHONG_HONG_MODE_COOL = "cool"
ZHONG_HONG_MODE_HEAT = "heat"
ZHONG_HONG_MODE_DRY = "dry"
ZHONG_HONG_MODE_FAN_ONLY = "fan_only"


MODE_TO_STATE = {
    ZHONG_HONG_MODE_COOL: HVACMode.COOL,
    ZHONG_HONG_MODE_HEAT: HVACMode.HEAT,
    ZHONG_HONG_MODE_DRY: HVACMode.DRY,
    ZHONG_HONG_MODE_FAN_ONLY: HVACMode.FAN_ONLY,
}


def _send_failed(command: str) -> HomeAssistantError:
    """Return the error raised when a command cannot be sent."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="send_command_failed",
        translation_placeholders={"command": command},
    )


def _create_deprecated_yaml_issue(hass: HomeAssistant) -> None:
    """Tell the user their YAML configuration has been imported."""
    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        is_persistent=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )


def _create_import_failed_issue(hass: HomeAssistant, reason: str, host: str) -> None:
    """Tell the user which part of their YAML the gateway did not answer."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_yaml_import_issue_{reason}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key=f"deprecated_yaml_import_issue_{reason}",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
            "host": host,
        },
    )


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import the YAML configuration of the ZhongHong HVAC platform."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_HOST: config[CONF_HOST],
            CONF_PORT: config[CONF_PORT],
            CONF_GATEWAY_ADDRESS: config[CONF_GATEWAY_ADDRESS],
        },
    )

    # Only a configuration that made it into an entry may be asked to be
    # removed. Telling the user to delete YAML that was never imported would
    # leave the integration with nothing at all.
    if (
        result["type"] is FlowResultType.ABORT
        and (reason := result["reason"]) != "already_configured"
    ):
        _create_import_failed_issue(hass, reason, config[CONF_HOST])
        return

    _create_deprecated_yaml_issue(hass)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZhongHongConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the ZhongHong climate entities from a config entry."""
    data = entry.runtime_data
    async_add_entities(
        ZhongHongClimate(data.coordinator, entry, address, device)
        for address, device in data.devices.items()
    )


class ZhongHongClimate(CoordinatorEntity[ZhongHongCoordinator], ClimateEntity):
    """Representation of an air conditioner behind a ZhongHong gateway."""

    _attr_hvac_modes = [
        HVACMode.COOL,
        HVACMode.HEAT,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.OFF,
    ]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_target_temperature_step = 1
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    # Two of the five speeds the gateway addresses have no name of their own in
    # the climate component, so they are named here.
    _attr_translation_key = "air_conditioner"

    def __init__(
        self,
        coordinator: ZhongHongCoordinator,
        entry: ZhongHongConfigEntry,
        address: DeviceAddress,
        device: ZhongHongHVAC,
    ) -> None:
        """Set up a ZhongHong climate device."""
        super().__init__(coordinator)
        self._device = device
        addr_out, addr_in = address
        self._attr_name = f"AC {addr_out}-{addr_in}"
        self._attr_unique_id = device_unique_id(entry, address)
        self._attr_fan_modes = entry.options.get(CONF_FAN_MODES, ALL_FAN_MODES)

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._device.current_temperature

    @property
    @override
    def native_target_temperature(self) -> float | None:
        """Return the temperature the device is set to."""
        return self._device.target_temperature

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return current operation ie. heat, cool, idle."""
        if not self.is_on:
            return HVACMode.OFF
        if (operation := self._device.current_operation) is None:
            return None
        return MODE_TO_STATE.get(operation.lower())

    @property
    def is_on(self) -> bool:
        """Return true if on."""
        return self._device.is_on

    @property
    @override
    def fan_mode(self) -> str | None:
        """Return the fan setting."""
        if not (fan_mode := self._device.current_fan_mode):
            return None
        return FAN_MODE_REVERSE_MAP.get(fan_mode, fan_mode)

    @property
    @override
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return self._device.min_temp

    @property
    @override
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return self._device.max_temp

    async def _command(
        self, command: str, send: Callable[..., bool], *args: Any
    ) -> None:
        """Send a command to the unit, and re-read it shortly after.

        The library talks to the gateway over a blocking socket, so the call
        goes to the executor. The unit reports the new state itself once it
        acts on the command, so the re-read is only there for the reports that
        go missing.
        """
        if not await self.hass.async_add_executor_job(send, *args):
            raise _send_failed(command)

        self.coordinator.async_schedule_readback()

    @override
    async def async_turn_on(self) -> None:
        """Turn on ac."""
        await self._command("turn-on", self._device.turn_on)

    @override
    async def async_turn_off(self) -> None:
        """Turn off ac."""
        await self._command("turn-off", self._device.turn_off)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        if (temperature := kwargs.get(ClimateServiceArgument.TEMPERATURE)) is not None:
            await self._command(
                "temperature", self._device.set_temperature, temperature
            )

        if (operation_mode := kwargs.get(ClimateServiceArgument.HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(operation_mode)

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target operation mode."""
        if hvac_mode == HVACMode.OFF:
            if self.is_on:
                await self.async_turn_off()
            return

        if not self.is_on:
            await self.async_turn_on()

        await self._command("mode", self._device.set_operation_mode, hvac_mode.upper())

    @override
    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        mapped_mode = FAN_MODE_MAP.get(fan_mode)
        if not mapped_mode:
            LOGGER.error("Unsupported fan mode: %s", fan_mode)
            return

        await self._command("fan", self._device.set_fan_mode, mapped_mode)
