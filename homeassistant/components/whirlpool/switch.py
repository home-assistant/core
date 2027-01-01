"""Switch platform for the Whirlpool Appliances integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from whirlpool.microwave import Microwave
from whirlpool.types import CommandResult

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .entity import WhirlpoolEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class WhirlpoolMicrowaveSwitchDescription(SwitchEntityDescription):
    """Describes a Whirlpool microwave switch entity."""

    value_fn: Callable[[Microwave], bool | None]
    set_fn: Callable[[Microwave, bool], Awaitable[CommandResult]]
    supported_fn: Callable[[Microwave], bool]


MICROWAVE_SWITCHES: tuple[WhirlpoolMicrowaveSwitchDescription, ...] = (
    WhirlpoolMicrowaveSwitchDescription(
        key="control_lock",
        translation_key="microwave_control_lock",
        value_fn=lambda microwave: microwave.get_control_locked(),
        set_fn=lambda microwave, on: microwave.set_control_locked(on),
        supported_fn=lambda microwave: microwave.supports_control_lock(),
    ),
    WhirlpoolMicrowaveSwitchDescription(
        key="sabbath_mode",
        translation_key="microwave_sabbath_mode",
        value_fn=lambda microwave: microwave.get_sabbath_mode(),
        set_fn=lambda microwave, on: microwave.set_sabbath_mode(on),
        supported_fn=lambda microwave: microwave.supports_sabbath_mode(),
    ),
    WhirlpoolMicrowaveSwitchDescription(
        key="quiet_mode",
        translation_key="microwave_quiet_mode",
        value_fn=lambda microwave: microwave.get_quiet_mode(),
        set_fn=lambda microwave, on: microwave.set_quiet_mode(on),
        supported_fn=lambda microwave: microwave.supports_quiet_mode(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switch platform."""
    appliances_manager = config_entry.runtime_data
    async_add_entities(
        WhirlpoolMicrowaveSwitch(microwave, description)
        for microwave in appliances_manager.microwaves
        for description in MICROWAVE_SWITCHES
        if description.supported_fn(microwave)
    )


class WhirlpoolMicrowaveSwitch(WhirlpoolEntity, SwitchEntity):
    """Switch for a microwave setting."""

    _appliance: Microwave
    entity_description: WhirlpoolMicrowaveSwitchDescription

    def __init__(
        self, appliance: Microwave, description: WhirlpoolMicrowaveSwitchDescription
    ) -> None:
        """Initialize the microwave switch."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description = description

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the setting is on."""
        return self.entity_description.value_fn(self._appliance)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        WhirlpoolMicrowaveSwitch._check_service_request(
            await self.entity_description.set_fn(self._appliance, True)
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        WhirlpoolMicrowaveSwitch._check_service_request(
            await self.entity_description.set_fn(self._appliance, False)
        )
