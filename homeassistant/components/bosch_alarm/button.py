"""Support for Bosch Alarm Panel buttons."""

from typing import override

from bosch_alarm_mode2 import Panel, PanelFeature
from bosch_alarm_mode2.connection import NackError

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import BoschAlarmEntity
from .types import BoschAlarmConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BoschAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up button entities for a bosch alarm panel."""
    panel = config_entry.runtime_data
    unique_id = config_entry.unique_id or config_entry.entry_id

    if PanelFeature.PANIC_ALARM in panel.supported_features:
        async_add_entities([PanicAlarmButton(panel, unique_id)])


class PanicAlarmButton(BoschAlarmEntity, ButtonEntity):
    """A button that raises a panic alarm on a bosch alarm panel."""

    _attr_translation_key = "panic_alarm"

    def __init__(self, panel: Panel, unique_id: str) -> None:
        """Set up a panic alarm button for a bosch alarm panel."""
        super().__init__(panel, unique_id)
        self._attr_unique_id = f"{unique_id}_panic_alarm"

    @override
    async def async_press(self) -> None:
        """Raise a panic alarm."""
        try:
            await self.panel.panic_alarm()
        except NackError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panic_alarm_failed"
            ) from err
