"""The select platform for Whirlpool Appliances."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, override

from whirlpool.microwave import HoodLightColor, Microwave
from whirlpool.oven import Cavity as OvenCavity, CookMode, Oven
from whirlpool.refrigerator import Refrigerator
from whirlpool.types import CommandResult

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .const import DOMAIN
from .entity import WhirlpoolEntity, WhirlpoolOvenEntity

PARALLEL_UPDATES = 1

OVEN_COOK_MODES: Final[dict[CookMode, str]] = {
    CookMode.Standby: "standby",
    CookMode.Bake: "bake",
    CookMode.ConvectBake: "convection_bake",
    CookMode.Broil: "broil",
    CookMode.ConvectBroil: "convection_broil",
    CookMode.ConvectRoast: "convection_roast",
    CookMode.KeepWarm: "keep_warm",
    CookMode.AirFry: "air_fry",
}
OPTION_TO_OVEN_COOK_MODE: Final = {v: k for k, v in OVEN_COOK_MODES.items()}

# Target temperature (Celsius) used when a mode is selected while the oven is
# idle and has no target set yet.
DEFAULT_OVEN_TEMP = 175


@dataclass(frozen=True, kw_only=True)
class WhirlpoolSelectDescription(SelectEntityDescription):
    """Class describing Whirlpool select entities."""

    value_fn: Callable[[Refrigerator], str | None]
    set_fn: Callable[[Refrigerator, str], Awaitable[CommandResult]]


REFRIGERATOR_DESCRIPTIONS: Final[tuple[WhirlpoolSelectDescription, ...]] = (
    WhirlpoolSelectDescription(
        key="refrigerator_temperature_level",
        translation_key="refrigerator_temperature_level",
        options=["-4", "-2", "0", "3", "5"],
        unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda fridge: (
            str(val) if (val := fridge.get_offset_temp()) is not None else None
        ),
        set_fn=lambda fridge, option: fridge.set_offset_temp(int(option)),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the select platform."""
    appliances_manager = config_entry.runtime_data

    entities: list[SelectEntity] = [
        WhirlpoolSelectEntity(refrigerator, description)
        for refrigerator in appliances_manager.refrigerators
        for description in REFRIGERATOR_DESCRIPTIONS
    ]
    entities.extend(
        WhirlpoolOvenCookModeSelect(oven, cavity)
        for oven in appliances_manager.ovens
        for cavity in (OvenCavity.Upper, OvenCavity.Lower)
        if oven.get_oven_cavity_exists(cavity)
    )
    entities.extend(
        WhirlpoolMicrowaveHoodLightColorSelect(microwave)
        for microwave in appliances_manager.microwaves
        if microwave.supports_hood_light_color()
    )
    async_add_entities(entities)


class WhirlpoolSelectEntity(WhirlpoolEntity, SelectEntity):
    """Whirlpool select entity."""

    _appliance: Refrigerator

    def __init__(
        self, appliance: Refrigerator, description: WhirlpoolSelectDescription
    ) -> None:
        """Initialize the select entity."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description: WhirlpoolSelectDescription = description

    @override
    @property
    def current_option(self) -> str | None:
        """Retrieve currently selected option."""
        return self.entity_description.value_fn(self._appliance)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the selected option."""
        try:
            WhirlpoolSelectEntity._check_service_request(
                await self.entity_description.set_fn(self._appliance, option)
            )
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value_set",
            ) from err


class WhirlpoolOvenCookModeSelect(WhirlpoolOvenEntity, SelectEntity):
    """Settable cook mode for an oven cavity."""

    _attr_options = list(OVEN_COOK_MODES.values())

    def __init__(self, appliance: Oven, cavity: OvenCavity) -> None:
        """Initialize the oven cook mode select."""
        super().__init__(appliance, cavity, "oven_cook_mode", "-cook_mode")

    @override
    @property
    def current_option(self) -> str | None:
        """Return the current cook mode, if it is a selectable one."""
        if (mode := self._appliance.get_cook_mode(self.cavity)) is None:
            return None
        return OVEN_COOK_MODES.get(mode)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the cook mode, keeping the current/last target temperature."""
        mode = OPTION_TO_OVEN_COOK_MODE[option]
        try:
            if mode is CookMode.Standby:
                # Standby is the idle state: the oven reaches it by cancelling
                # the current cook, not by starting a "standby" cook.
                result = await self._appliance.stop_cook(self.cavity)
            else:
                current = self._appliance.get_cook_mode(self.cavity)
                if current not in (None, CookMode.Standby, mode):
                    # Like the Whirlpool app, the oven doesn't change the mode
                    # of a running cook: it ignores the command.
                    raise ServiceValidationError(
                        translation_domain=DOMAIN,
                        translation_key="cook_mode_change_while_cooking",
                    )
                target = self._appliance.get_target_temp(self.cavity)
                if target is None:
                    target = DEFAULT_OVEN_TEMP
                result = await self._appliance.set_cook(
                    target_temp=target,
                    mode=mode,
                    cavity=self.cavity,
                )
            WhirlpoolOvenCookModeSelect._check_service_request(result)
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value_set",
            ) from err


HOOD_LIGHT_COLORS: dict[HoodLightColor, str] = {
    HoodLightColor.WarmWhite: "warm_white",
    HoodLightColor.NaturalWhite: "natural_white",
    HoodLightColor.CoolWhite: "cool_white",
}
OPTION_TO_HOOD_LIGHT_COLOR = {value: key for key, value in HOOD_LIGHT_COLORS.items()}


class WhirlpoolMicrowaveHoodLightColorSelect(WhirlpoolEntity, SelectEntity):
    """Hood light color for a microwave."""

    _appliance: Microwave
    _attr_translation_key = "microwave_hood_light_color"
    _attr_options = list(HOOD_LIGHT_COLORS.values())

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave hood light color select."""
        super().__init__(appliance, unique_id_suffix="-hood_light_color")

    @property
    @override
    def current_option(self) -> str | None:
        """Return the current hood light color."""
        if (color := self._appliance.get_hood_light_color()) is None:
            return None
        return HOOD_LIGHT_COLORS.get(color)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the hood light color."""
        WhirlpoolMicrowaveHoodLightColorSelect._check_service_request(
            await self._appliance.set_hood_light_color(
                OPTION_TO_HOOD_LIGHT_COLOR[option]
            )
        )
