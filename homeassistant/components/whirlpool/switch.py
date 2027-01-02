"""Switches for Whirlpool air conditioners."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from aiohttp import ClientError
from whirlpool.aircon import Aircon
from whirlpool.types import CommandResult

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .const import DOMAIN
from .entity import WhirlpoolEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class AirConSwitchEntityDescription(SwitchEntityDescription):
    """Describe an optional air conditioner switch."""

    is_on_fn: Callable[[Aircon], bool | None]
    set_fn: Callable[[Aircon, bool], Awaitable[CommandResult]]


SWITCHES = {
    "ecoMode": AirConSwitchEntityDescription(
        key="eco",
        translation_key="eco",
        is_on_fn=lambda ac: ac.get_eco_mode(),
        set_fn=lambda ac, enabled: ac.set_eco_mode(enabled),
    ),
    "quietMode": AirConSwitchEntityDescription(
        key="quiet",
        translation_key="quiet",
        is_on_fn=lambda ac: ac.get_quiet_mode(),
        set_fn=lambda ac, enabled: ac.set_quiet_mode(enabled),
    ),
    "turboMode": AirConSwitchEntityDescription(
        key="turbo",
        translation_key="turbo",
        is_on_fn=lambda ac: ac.get_turbo_mode(),
        set_fn=lambda ac, enabled: ac.set_turbo_mode(enabled),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switches advertised by each air conditioner model."""
    async_add_entities(
        AirConSwitch(appliance, SWITCHES[control.value])
        for appliance in config_entry.runtime_data.aircons
        if hasattr(appliance, "get_supported_controls")
        for control in appliance.get_supported_controls() or ()
        if control.value in SWITCHES
    )


class AirConSwitch(WhirlpoolEntity, SwitchEntity):
    """A mode switch on a Whirlpool air conditioner."""

    _appliance: Aircon
    entity_description: AirConSwitchEntityDescription

    def __init__(
        self, appliance: Aircon, description: AirConSwitchEntityDescription
    ) -> None:
        """Initialize the mode switch."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description = description

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state reported by the air conditioner."""
        return self.entity_description.is_on_fn(self._appliance)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the mode."""
        await self._async_set_mode(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the mode."""
        await self._async_set_mode(False)

    async def _async_set_mode(self, enabled: bool) -> None:
        """Ask the air conditioner to change the mode."""
        try:
            result = await self.entity_description.set_fn(self._appliance, enabled)
        except (ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="request_failed"
            ) from err
        self._check_service_request(result)
