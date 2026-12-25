"""Switch platform for aerosmart."""

from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AerosmartConfigEntry
from .entity import AerosmartEntity, AerosmartEntityDescription

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AerosmartSwitchEntityDescription(
    SwitchEntityDescription, AerosmartEntityDescription
):
    """Describe an aerosmart boost switch."""


SWITCH_DESCRIPTIONS: tuple[AerosmartSwitchEntityDescription, ...] = (
    AerosmartSwitchEntityDescription(
        key="heating_boost",
        translation_key="heating_boost",
        component="boost_functions_ventilation",
        attribute="function_heizung_plus",
    ),
    AerosmartSwitchEntityDescription(
        key="bathroom_boost",
        translation_key="bathroom_boost",
        component="boost_functions_heat_pump",
        attribute="function_bad_plus",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AerosmartConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up aerosmart boost switches."""
    runtime = entry.runtime_data
    async_add_entities(
        AerosmartSwitch(runtime.coordinator_for(description.component), description)
        for description in SWITCH_DESCRIPTIONS
    )


class AerosmartSwitch(AerosmartEntity, SwitchEntity):
    """Represent an aerosmart boost function."""

    entity_description: AerosmartSwitchEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the confirmed state of the boost function."""
        component = getattr(self.coordinator.device, self.entity_description.component)
        value = getattr(component, self.entity_description.attribute)
        return None if value is None else bool(value)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the boost function."""
        await self._async_write_verified(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the boost function."""
        await self._async_write_verified(False)
