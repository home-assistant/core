"""Water heater platform for La Marzocco espresso machines."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast, override

from pylamarzocco import LaMarzoccoMachine
from pylamarzocco.const import MachineMode, ModelName, WidgetType
from pylamarzocco.exceptions import LaMarzoccoError
from pylamarzocco.models import BluetoothMachineTelemetry, CoffeeBoiler, MachineStatus

from homeassistant.components.water_heater import (
    STATE_ECO,
    STATE_ELECTRIC,
    WaterHeaterEntity,
    WaterHeaterEntityDescription,
    WaterHeaterEntityFeature,
    WaterHeaterServiceArgument,
)
from homeassistant.const import STATE_OFF, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import (
    LaMarzoccoBluetoothUpdateCoordinator,
    LaMarzoccoConfigEntry,
    LaMarzoccoUpdateCoordinator,
)
from .entity import (
    LaMarzoccoEntity,
    LaMarzoccoEntityDescription,
    async_add_supported_entities,
)

PARALLEL_UPDATES = 1

MACHINE_MODE_TO_OPERATION = {
    MachineMode.BREWING_MODE: STATE_ELECTRIC,
    MachineMode.ECO_MODE: STATE_ECO,
    MachineMode.STANDBY: STATE_OFF,
}


@dataclass(frozen=True, kw_only=True)
class LaMarzoccoWaterHeaterEntityDescription(
    LaMarzoccoEntityDescription,
    WaterHeaterEntityDescription,
):
    """Description of a La Marzocco water heater entity."""

    widget_type: WidgetType
    current_temperature_fn: Callable[[BluetoothMachineTelemetry], float | None]
    set_temperature_fn: Callable[[LaMarzoccoMachine, float], Awaitable[bool]]


ENTITIES: tuple[LaMarzoccoWaterHeaterEntityDescription, ...] = (
    LaMarzoccoWaterHeaterEntityDescription(
        key="coffee_boiler",
        translation_key="coffee_boiler",
        bt_offline_mode=True,
        widget_type=WidgetType.CM_COFFEE_BOILER,
        current_temperature_fn=lambda telemetry: telemetry.coffee_boiler_temperature,
        set_temperature_fn=lambda machine, temperature: (
            machine.set_coffee_target_temperature(temperature=temperature)
        ),
        supported_fn=lambda coordinator: (
            WidgetType.CM_COFFEE_BOILER in coordinator.device.dashboard.config
        ),
    ),
    LaMarzoccoWaterHeaterEntityDescription(
        key="steam_boiler",
        translation_key="steam_boiler",
        bt_offline_mode=True,
        widget_type=WidgetType.CM_STEAM_BOILER_TEMPERATURE,
        current_temperature_fn=lambda telemetry: telemetry.steam_boiler_temperature,
        set_temperature_fn=lambda machine, temperature: (
            machine.set_steam_target_temperature(temperature=temperature)
        ),
        # the other models only have steam levels or no steam target
        supported_fn=lambda coordinator: (
            coordinator.device.dashboard.model_name
            in (ModelName.GS3_AV, ModelName.GS3_MP)
            and WidgetType.CM_STEAM_BOILER_TEMPERATURE
            in coordinator.device.dashboard.config
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LaMarzoccoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up water heater entities."""
    # the current temperature is only sent over Bluetooth
    if (bluetooth_coordinator := entry.runtime_data.bluetooth_coordinator) is None:
        return

    coordinator = entry.runtime_data.config_coordinator
    async_add_supported_entities(
        coordinator,
        async_add_entities,
        ENTITIES,
        lambda description: LaMarzoccoWaterHeaterEntity(
            coordinator, description, bluetooth_coordinator
        ),
    )


class LaMarzoccoWaterHeaterEntity(LaMarzoccoEntity, WaterHeaterEntity):
    """La Marzocco boiler water heater entity."""

    entity_description: LaMarzoccoWaterHeaterEntityDescription
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = WaterHeaterEntityFeature.TARGET_TEMPERATURE

    def __init__(
        self,
        coordinator: LaMarzoccoUpdateCoordinator,
        entity_description: LaMarzoccoWaterHeaterEntityDescription,
        bluetooth_coordinator: LaMarzoccoBluetoothUpdateCoordinator,
    ) -> None:
        """Initialize the boiler entity."""
        super().__init__(coordinator, entity_description, bluetooth_coordinator)
        boiler = self._boiler
        self._attr_min_temp = boiler.target_temperature_min
        self._attr_max_temp = boiler.target_temperature_max
        self._attr_target_temperature_step = boiler.target_temperature_step

    @property
    def _boiler(self) -> CoffeeBoiler:
        """Return the boiler widget."""
        # the steam boiler temperature widget extends the coffee boiler widget
        return cast(
            CoffeeBoiler,
            self.coordinator.device.dashboard.config[
                self.entity_description.widget_type
            ],
        )

    @property
    @override
    def current_operation(self) -> str | None:
        """Return the operation of the boiler."""
        if not self._boiler.enabled:
            return STATE_OFF
        config = self.coordinator.device.dashboard.config
        if WidgetType.CM_MACHINE_STATUS not in config:
            return None
        machine_status = cast(MachineStatus, config[WidgetType.CM_MACHINE_STATUS])
        return MACHINE_MODE_TO_OPERATION[machine_status.mode]

    @property
    @override
    def native_current_temperature(self) -> float | None:
        """Return the current boiler temperature."""
        return self.entity_description.current_temperature_fn(
            self.coordinator.device.bluetooth_telemetry
        )

    @property
    @override
    def native_target_temperature(self) -> float:
        """Return the boiler target temperature."""
        return self._boiler.target_temperature

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the boiler target temperature."""
        temperature = kwargs[WaterHeaterServiceArgument.TEMPERATURE]
        boiler = self._boiler
        if not (
            boiler.target_temperature_min
            <= temperature
            <= boiler.target_temperature_max
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="temperature_out_of_range",
                translation_placeholders={
                    "temperature": str(temperature),
                    "min_temp": str(boiler.target_temperature_min),
                    "max_temp": str(boiler.target_temperature_max),
                },
            )
        error = HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="set_temperature_error",
            translation_placeholders={"temperature": str(temperature)},
        )
        try:
            success = await self.entity_description.set_temperature_fn(
                self.coordinator.device, temperature
            )
        except (LaMarzoccoError, TimeoutError) as exc:
            raise error from exc
        if not success:
            raise error
        self.async_write_ha_state()
